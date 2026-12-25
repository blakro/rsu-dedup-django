# rsu-dedup-django

Démonstrateur technique accompagnant une candidature de consultant national
« Développement de bases de données » à l'UNICEF Niger (RSU / RRM).

Le projet reprend en Django la chaîne construite dans le dépôt
[`kobo-rsu-niger`](https://github.com/blakro/kobo-rsu-niger) : import des
soumissions KoBoToolbox, rapprochement d'identité des ménages, arbitrage
humain des doublons.

**Contrainte dominante : le code doit être défendable en entretien
technique.** Toute abstraction que l'auteur ne pourrait pas expliquer de
mémoire est un défaut, pas une qualité.

## Règle non négociable

**Aucune fusion automatique de ménages.** Le service de rapprochement
produit des `PaireSuspecte` avec un score et des motifs ; il ne modifie
jamais un `Menage`. Le changement de statut d'une paire est un acte humain,
tracé, réversible.

Une fusion erronée exclut un ayant droit d'un transfert monétaire, alors
qu'un doublon non détecté coûte un versement en trop : l'asymétrie penche
du côté du contrôle humain.

## Contenu

- Django 5.x, SQLite, pas de conteneur.
- Une seule app : `registre`, quatre modèles (`Commune`, `Menage`, `Membre`,
  `PaireSuspecte`).
- Deux commandes de gestion : `importer_kobo` (lit un export CSV KoBo) et
  `rapprocher` (calcule les paires suspectes).
- Un service : [`registre/services/rapprochement.py`](registre/services/rapprochement.py)
  — normalisation des noms, blocage, scoring pondéré sur 100 (seuil 55).
- Deux vues : liste des paires suspectes, écran d'arbitrage d'une paire.
- Admin Django activé sur les quatre modèles.
- Les 266 communes du Niger avec leurs codes officiels (fixture
  [`communes.json`](registre/fixtures/communes.json)).
- 30 tests : normalisation, scoring, import, écrans (`registre/tests.py`).

## Quels ménages sont comparés

Jamais tous entre eux : seulement ceux qui partagent un même « bloc ».

1. Même commune, même squelette consonantique du nom, même sexe.
2. Même téléphone, ou même numéro de pièce, quelle que soit la commune : c'est
   ce qui retrouve un ménage déplacé, enrôlé à deux endroits.

Les ménages sont lus triés, bloc par bloc, sans charger la table en mémoire. Sur
des données fictives, `rapprocher` traite 100 000 ménages en une vingtaine de
secondes et 300 000 en deux minutes.

## Installation

Python 3.10+ requis (Django 5.2, version suivie jusqu'en 2028). Le dépôt inclut
un [`.devcontainer`](.devcontainer/devcontainer.json) prêt pour GitHub
Codespaces (Python 3.12, base créée automatiquement avec le conteneur).

```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py loaddata communes
```

## Jeu de données de démonstration

```bash
python manage.py importer_kobo demo/menages_demo.csv
python manage.py rapprocher
python manage.py runserver
```

Puis ouvrir `http://127.0.0.1:8000/` pour la liste des paires suspectes.

Le jeu de données ([`demo/menages_demo.csv`](demo/menages_demo.csv)) contient
huit ménages illustrant les quatre comportements attendus du rapprochement :

- **Garba Fati** et **Garba Halima** (coépouses : même nom, même village,
  même téléphone, concessions à ~1,5 m) remontent au-dessus du seuil et
  forment une paire suspecte (score 90) ;
- **Boukar Zeinabou**, déplacée, est enrôlée à Bosso puis à Diffa, à 87 km : la
  paire est retrouvée grâce au téléphone (score 66) ;
- **Issoufou Moussa** et **Issoufou Abdou** (frères du même village, écart
  d'âge de 15 ans) restent sous le seuil : aucune paire ;
- **Moussa Ibrahim** (Agadez) et **Moussa Ibrahim** (Diffa) sont des
  homonymes stricts mais ne sont jamais comparés, faute de bloc commun
  (communes différentes, aucun téléphone).

## Importer une vraie collecte

`scripts/kobo_export.py`, dans le dépôt
[`kobo-rsu-niger`](https://github.com/blakro/kobo-rsu-niger), extrait les
soumissions de KoBoToolbox et écrit un fichier `rsu_dedup_AAAAMMJJ_HHMM.csv` au
format attendu ici :

```bash
python manage.py importer_kobo chemin/vers/rsu_dedup_20260804_1200.csv
python manage.py rapprocher
```

Les deux commandes se relancent sans risque : l'import met à jour les ménages
déjà connus, et `rapprocher` ne touche jamais à une paire déjà arbitrée. Une
ligne inexploitable (commune inconnue, coordonnée illisible) est signalée et
ignorée, les autres sont importées.

## Tests

```bash
python manage.py test registre
```

Priorité à la normalisation et au scoring, cœur métier du projet et sujet le
plus probable en entretien : gémination des consonnes, racines onomastiques
zarma/haoussa, particules Ag/Ould/El, seuil de 55, blocage par commune. Le reste
couvre l'import (fuseaux horaires, lignes fausses, ménages de 40 personnes) et
les deux écrans, avec une vérification que l'arbitrage ne modifie jamais un
ménage.

## Intégration continue

Un workflow GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml))
vérifie qu'aucun modèle n'a changé sans sa migration, applique les migrations,
exécute `manage.py check` et la suite de tests, puis rejoue les commandes du jeu
de démonstration — à chaque modification.

## Hors périmètre

Volontairement absents de ce démonstrateur : Django REST Framework, Celery,
Redis, Docker, PostgreSQL, authentification personnalisée, framework CSS
compilé, signals, middleware sur mesure, système de permissions granulaire.

Ce sont des extensions plausibles pour une mise en production réelle du
RSU, pas des besoins de ce démonstrateur :

- **PostgreSQL** deviendrait nécessaire au-delà de quelques dizaines de
  milliers de ménages (verrouillage en écriture concurrente sous SQLite).
- **DRF** aurait du sens pour exposer le rapprochement à une application
  mobile de terrain (saisie hors-ligne, synchronisation).
- **Celery + Redis** permettraient de lancer `rapprocher` en tâche de fond
  sur la table complète, plutôt qu'en commande bloquante.
- **Authentification et permissions granulaires** seraient indispensables
  dès que plusieurs agents arbitrent en parallèle, pour tracer qui a le
  droit de faire quoi (aujourd'hui, `arbitre_par` est une simple saisie
  libre, sans contrôle d'identité).
- **Docker** faciliterait le déploiement multi-environnements une fois
  PostgreSQL introduit.

`settings.py` contient des réglages de démonstration : clé secrète publique,
`DEBUG = True`, toutes les adresses acceptées, aucune connexion demandée. Les
écrans affichent des noms, des téléphones et des positions : ne pas mettre ce
projet en ligne avec de vraies données sans changer ces quatre points.

## Limites connues du rapprochement

- La table de variantes onomastiques (`VARIANTES`) couvre les formes les plus
  fréquentes en zarma et haoussa. Elle est incomplète pour le tamasheq, le
  kanouri et le peul, et doit être enrichie campagne après campagne. Les noms
  normalisés étant calculés à l'import, relancer l'import après l'avoir
  modifiée.
- Deux doublons enrôlés dans des communes différentes, sans téléphone ni pièce
  en commun, restent invisibles.
- Un nom et un prénom inversés à la saisie changent de bloc : la paire peut
  échapper au rapprochement.
- Une paire garde son dernier arbitrage (qui, quand, commentaire), pas
  l'historique des précédents.
- Le seuil de 55 est repris tel quel de `kobo-rsu-niger` ; à recalibrer sur
  les premières centaines de fiches réelles.

Pondérations et justification détaillées : [`scoring.md`](scoring.md).
