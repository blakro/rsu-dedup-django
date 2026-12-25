"""Commande de gestion : importer_kobo.

Lit un export CSV de soumissions KoBoToolbox et crée ou met à jour les
ménages et leurs membres correspondants.

Les champs dérivés du ménage (nom_normalise, prenom_normalise, cle_blocage)
sont calculés à l'import, pas à la volée, via le service de rapprochement
(registre/services/rapprochement.py).

La commune de chaque ménage doit déjà exister en base (fixture
communes.json) : cet import ne crée pas de Commune.

Format attendu : le fichier rsu_dedup_*.csv que produit kobo_export.py (dépôt
kobo-rsu-niger). Une ligne par ménage, une colonne par champ simple
(submission_id, nom_chef, commune_code, ...) et, pour les membres, des colonnes
indexées membre_1_nom_complet, membre_1_lien_parente, ... membre_N_*.

Une ligne inexploitable est signalée et ignorée ; les autres sont importées.
"""

import csv
import re

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from registre.models import Commune, Menage, Membre
from registre.services.rapprochement import renseigner_champs_derives


def _lire_entier(valeur):
    valeur = (valeur or "").strip()
    return int(valeur) if valeur.isdigit() else None


def _lire_decimal(valeur):
    """Accepte la virgule décimale. Une valeur illisible est refusée plus loin
    par le modèle (ValidationError)."""
    return (valeur or "").strip().replace(",", ".") or None


def _lire_booleen(valeur, si_vide=False):
    valeur = (valeur or "").strip().lower()
    return valeur in {"1", "true", "vrai", "oui"} if valeur else si_vide


def _lire_code(valeur):
    """Numéro de téléphone ou de pièce sans séparateurs, pour que NE-2019-4471
    et NE20194471 soient reconnus comme identiques."""
    return re.sub(r"[^A-Z0-9]", "", (valeur or "").upper())


def _lire_date(valeur):
    """Lit une date ISO. Sans fuseau horaire, elle est prise à l'heure de
    Niamey (réglage TIME_ZONE)."""
    try:
        date = parse_datetime((valeur or "").strip())
    except ValueError:  # date bien formée mais impossible, comme le 31 février
        return None
    if date and timezone.is_naive(date):
        date = timezone.make_aware(date)
    return date


class Command(BaseCommand):
    help = "Importe les ménages et leurs membres depuis un export CSV KoBoToolbox."

    def add_arguments(self, parser):
        parser.add_argument("chemin_csv", type=str, help="Chemin du fichier CSV à importer.")

    def handle(self, *args, **options):
        chemin_csv = options["chemin_csv"]

        try:
            # utf-8-sig : accepte aussi un CSV réenregistré par Excel
            fichier = open(chemin_csv, newline="", encoding="utf-8-sig")
        except OSError as erreur:
            raise CommandError(f"Impossible de lire {chemin_csv} : {erreur}")

        nb_crees = nb_maj = nb_ignores = 0

        with fichier:
            lecteur = csv.DictReader(fichier)
            for ligne in lecteur:
                try:
                    with transaction.atomic():  # le ménage et ses membres, ou rien
                        menage, cree = self._importer_menage(ligne)
                        self._importer_membres(menage, ligne)
                except (ValidationError, IntegrityError) as erreur:
                    nb_ignores += 1
                    messages = getattr(erreur, "messages", [str(erreur)])
                    self.stderr.write(self.style.WARNING(
                        f"Ligne {lecteur.line_num} ignorée : {' '.join(messages)}"
                    ))
                    continue
                nb_crees += 1 if cree else 0
                nb_maj += 0 if cree else 1

        self.stdout.write(self.style.SUCCESS(
            f"Import terminé : {nb_crees} ménage(s) créé(s), "
            f"{nb_maj} mis à jour, {nb_ignores} ignoré(s)."
        ))

    def _importer_menage(self, ligne):
        submission_id = (ligne.get("submission_id") or "").strip()
        code_commune = (ligne.get("commune_code") or "").strip()

        if not submission_id:
            raise ValidationError("submission_id manquant.")

        try:
            commune = Commune.objects.get(code=code_commune)
        except Commune.DoesNotExist:
            raise ValidationError(f"commune inconnue « {code_commune} » ({submission_id}).")

        menage, cree = Menage.objects.update_or_create(
            submission_id=submission_id,
            defaults={
                "cle_menage": (ligne.get("cle_menage") or "").strip(),
                "nom_chef": (ligne.get("nom_chef") or "").strip(),
                "prenom_chef": (ligne.get("prenom_chef") or "").strip(),
                "surnom": (ligne.get("surnom") or "").strip(),
                "sexe": (ligne.get("sexe") or "").strip().upper(),
                "age": _lire_entier(ligne.get("age")),
                "situation_matrimoniale": (ligne.get("situation_matrimoniale") or "").strip(),
                "nb_epouses": _lire_entier(ligne.get("nb_epouses")),
                "type_piece": (ligne.get("type_piece") or "").strip(),
                "num_piece": _lire_code(ligne.get("num_piece")),
                "telephone": _lire_code(ligne.get("telephone")),
                "telephone_alt": _lire_code(ligne.get("telephone_alt")),
                "commune": commune,
                "village": (ligne.get("village") or "").strip(),
                "latitude": _lire_decimal(ligne.get("latitude")),
                "longitude": _lire_decimal(ligne.get("longitude")),
                "taille_declaree": _lire_entier(ligne.get("taille_declaree")),
                "statut_residence": (ligne.get("statut_residence") or "").strip(),
                "score_vulnerabilite": _lire_decimal(ligne.get("score_vulnerabilite")),
                "code_enqueteur": (ligne.get("code_enqueteur") or "").strip(),
                "date_soumission": _lire_date(ligne.get("date_soumission")),
            },
        )
        renseigner_champs_derives(menage)
        menage.save(update_fields=["nom_normalise", "prenom_normalise", "cle_blocage"])
        return menage, cree

    def _importer_membres(self, menage, ligne):
        menage.membres.all().delete()

        membres = []
        rang = 1
        while f"membre_{rang}_nom_complet" in ligne:
            prefixe = f"membre_{rang}_"
            nom_complet = (ligne[f"{prefixe}nom_complet"] or "").strip()
            if nom_complet:
                membres.append(Membre(
                    menage=menage,
                    rang=rang,
                    nom_complet=nom_complet,
                    lien_parente=(ligne.get(f"{prefixe}lien_parente") or "").strip(),
                    sexe=(ligne.get(f"{prefixe}sexe") or "").strip().upper(),
                    age=_lire_entier(ligne.get(f"{prefixe}age")),
                    # question posée de 6 à 17 ans seulement : vide = sans objet
                    scolarise=_lire_booleen(ligne.get(f"{prefixe}scolarise"), si_vide=None),
                    handicap=_lire_booleen(ligne.get(f"{prefixe}handicap")),
                    perimetre_brachial=_lire_decimal(ligne.get(f"{prefixe}perimetre_brachial")),
                    oedemes=_lire_booleen(ligne.get(f"{prefixe}oedemes")),
                    mas=_lire_booleen(ligne.get(f"{prefixe}mas")),
                ))
            rang += 1
        Membre.objects.bulk_create(membres)
