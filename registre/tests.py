"""Tests du registre, centrés sur la normalisation et le scoring : c'est le
cœur métier du rapprochement et le sujet le plus probable en entretien
(voir CLAUDE.md, section « Tests »). Viennent ensuite l'import et les écrans."""

import csv
import io
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import Commune, Membre, Menage, PaireSuspecte
from .services.rapprochement import (
    SEUIL_SCORE,
    VARIANTES,
    calculer_score,
    normaliser_nom,
    rapprocher_menages,
    renseigner_champs_derives,
)


class NormalisationTests(SimpleTestCase):
    """Tests purs sur les chaînes : pas de base de données nécessaire."""

    def test_consonnes_geminees_abdoullaye_abdoulaye(self):
        self.assertEqual(normaliser_nom("Abdoullaye"), normaliser_nom("Abdoulaye"))

    def test_racine_onomastique_mahamadou_mohamed(self):
        self.assertEqual(normaliser_nom("Mahamadou"), normaliser_nom("Mohamed"))

    def test_particule_ag_mohamed(self):
        self.assertEqual(normaliser_nom("Ag Mohamed"), normaliser_nom("Mohamed"))

    def test_chaque_variante_de_la_table_est_reconnue(self):
        for racine, variantes in VARIANTES.items():
            for variante in variantes:
                self.assertEqual(normaliser_nom(variante), racine, variante)

    def test_noms_differents_restent_differents(self):
        self.assertNotEqual(normaliser_nom("Garba"), normaliser_nom("Moussa"))

    def test_nom_vide(self):
        self.assertEqual(normaliser_nom(""), "")


class RapprochementTests(TestCase):
    """Tests de scoring et de blocage, avec de vrais Menage en base."""

    @classmethod
    def setUpTestData(cls):
        cls.commune_a = Commune.objects.create(
            code="NE001006001", nom="Agadez", departement="Tchirozérine", region="Agadez"
        )
        cls.commune_b = Commune.objects.create(
            code="NE002002002", nom="Diffa", departement="Diffa", region="Diffa"
        )

    def _creer_menage(self, **kwargs):
        defaults = {
            "submission_id": uuid4().hex,
            "commune": self.commune_a,
            "sexe": "M",
        }
        defaults.update(kwargs)
        menage = Menage(**defaults)
        renseigner_champs_derives(menage)
        menage.save()
        return menage

    def test_freres_meme_village_restent_sous_le_seuil(self):
        frere_1 = self._creer_menage(nom_chef="Issoufou", prenom_chef="Moussa", age=45, village="Tanout")
        frere_2 = self._creer_menage(nom_chef="Issoufou", prenom_chef="Abdou", age=30, village="Tanout")

        score, _ = calculer_score(frere_1, frere_2)

        self.assertLess(score, SEUIL_SCORE)

    def test_coepouses_remontent_au_dessus_du_seuil(self):
        epouse_1 = self._creer_menage(
            nom_chef="Garba", prenom_chef="Fati", sexe="F", age=28, village="Tanout",
            telephone="90112233", latitude="17.000000", longitude="8.000000",
        )
        epouse_2 = self._creer_menage(
            nom_chef="Garba", prenom_chef="Halima", sexe="F", age=25, village="Tanout",
            telephone="90112233", latitude="17.000010", longitude="8.000010",
        )

        score, motifs = calculer_score(epouse_1, epouse_2)

        self.assertGreaterEqual(score, SEUIL_SCORE)
        self.assertTrue(any("téléphone" in motif for motif in motifs))

    def test_sexe_different_penalise_le_score(self):
        menage_1 = self._creer_menage(nom_chef="Hama", prenom_chef="Issa", sexe="M")
        menage_2 = self._creer_menage(nom_chef="Hama", prenom_chef="Issa", sexe="F")

        score, motifs = calculer_score(menage_1, menage_2)

        self.assertTrue(any("sexe différent" in motif for motif in motifs))

    def test_homonyme_autre_region_non_compare_faute_de_bloc_commun(self):
        self._creer_menage(nom_chef="Moussa", prenom_chef="Ibrahim", commune=self.commune_a)
        self._creer_menage(nom_chef="Moussa", prenom_chef="Ibrahim", commune=self.commune_b)

        nb_paires = rapprocher_menages()

        self.assertEqual(nb_paires, 0)
        self.assertEqual(PaireSuspecte.objects.count(), 0)

    def test_rapprocher_menages_cree_une_paire_au_dessus_du_seuil(self):
        self._creer_menage(
            nom_chef="Garba", prenom_chef="Fati", sexe="F", age=28, village="Tanout",
            telephone="90112233", latitude="17.000000", longitude="8.000000",
        )
        self._creer_menage(
            nom_chef="Garba", prenom_chef="Halima", sexe="F", age=25, village="Tanout",
            telephone="90112233", latitude="17.000010", longitude="8.000010",
        )

        nb_paires = rapprocher_menages()

        self.assertEqual(nb_paires, 1)
        paire = PaireSuspecte.objects.get()
        self.assertEqual(paire.statut, PaireSuspecte.Statut.EN_ATTENTE)
        self.assertLess(paire.menage_a_id, paire.menage_b_id)

    def test_rapprocher_menages_est_idempotent(self):
        self._creer_menage(
            nom_chef="Garba", prenom_chef="Fati", sexe="F",
            telephone="90112233", village="Tanout",
        )
        self._creer_menage(
            nom_chef="Garba", prenom_chef="Halima", sexe="F",
            telephone="90112233", village="Tanout",
        )

        rapprocher_menages()
        nb_nouvelles_paires = rapprocher_menages()

        self.assertEqual(nb_nouvelles_paires, 0)
        self.assertEqual(PaireSuspecte.objects.count(), 1)

    def test_menage_deplace_retrouve_par_son_telephone(self):
        """Deux communes, donc deux clés de blocage : le téléphone fait le lien."""
        self._creer_menage(nom_chef="Boukar", prenom_chef="Zeinabou", sexe="F", age=38,
                           telephone="97334455", commune=self.commune_a)
        self._creer_menage(nom_chef="BOUKAR", prenom_chef="Zénabou", sexe="F", age=40,
                           telephone="97334455", commune=self.commune_b)

        self.assertEqual(rapprocher_menages(), 1)

    def test_paire_trouvee_par_plusieurs_blocages_enregistree_une_fois(self):
        for _ in range(2):
            self._creer_menage(nom_chef="Garba", prenom_chef="Issa",
                               telephone="90112233", num_piece="NE20194471")

        self.assertEqual(rapprocher_menages(), 1)

    def test_plus_de_mille_paires(self):
        """50 fiches identiques font 1 225 paires : SQLite refuse une requête
        qui les énumérerait toutes, d'où la comparaison faite en mémoire."""
        for _ in range(50):
            self._creer_menage(nom_chef="Garba", prenom_chef="Fati", sexe="F")

        self.assertEqual(rapprocher_menages(), 1225)
        self.assertEqual(rapprocher_menages(), 0)

    def test_rejouer_ne_touche_pas_a_un_arbitrage(self):
        for prenom in ("Fati", "Halima"):
            self._creer_menage(nom_chef="Garba", prenom_chef=prenom, sexe="F",
                               telephone="90112233", village="Tanout")
        rapprocher_menages()
        PaireSuspecte.objects.update(statut=PaireSuspecte.Statut.MENAGES_DISTINCTS)

        rapprocher_menages()

        self.assertEqual(PaireSuspecte.objects.get().statut,
                         PaireSuspecte.Statut.MENAGES_DISTINCTS)


class ImportTests(TestCase):
    """Commande importer_kobo, avec les 266 communes du fixture."""

    fixtures = ["communes"]

    LIGNE = {
        "submission_id": "101", "nom_chef": "Garba", "prenom_chef": "Issa", "sexe": "M",
        "age": "47", "commune_code": "NE006008004", "latitude": "13.65", "longitude": "1.92",
        "date_soumission": "2026-08-03T10:00:00+00:00",
        "membre_1_nom_complet": "Issa Garba", "membre_1_age": "47", "membre_1_scolarise": "",
    }

    def _importer(self, *lignes):
        """Écrit les lignes dans un CSV, l'importe et renvoie ce qu'affiche la commande."""
        colonnes = dict.fromkeys(cle for ligne in lignes for cle in ligne)
        with tempfile.TemporaryDirectory() as dossier:
            chemin = Path(dossier) / "export.csv"
            with open(chemin, "w", newline="", encoding="utf-8") as fichier:
                redacteur = csv.DictWriter(fichier, fieldnames=colonnes)
                redacteur.writeheader()
                redacteur.writerows(lignes)
            sortie, erreurs = io.StringIO(), io.StringIO()
            call_command("importer_kobo", chemin, stdout=sortie, stderr=erreurs)
        return sortie.getvalue() + erreurs.getvalue()

    def test_fixture_des_communes(self):
        self.assertEqual(Commune.objects.count(), 266)
        self.assertEqual(Commune.objects.values("region").distinct().count(), 8)

    def test_jeu_de_demonstration(self):
        """Ce qu'annonce le README : deux paires, et pas une de plus."""
        call_command("importer_kobo", settings.BASE_DIR / "demo" / "menages_demo.csv",
                     stdout=io.StringIO())
        rapprocher_menages()

        self.assertEqual(Menage.objects.count(), 8)
        self.assertEqual(
            list(PaireSuspecte.objects.values_list(
                "menage_a__submission_id", "menage_b__submission_id")),
            [("demo-001", "demo-002"), ("demo-007", "demo-008")],
        )

    def test_dates_kobo_avec_fuseau_et_dates_locales(self):
        self._importer(self.LIGNE,
                       {**self.LIGNE, "submission_id": "102", "date_soumission": "2026-08-03 11:00:00"})

        # 11 h à Niamey, c'est 10 h en temps universel : les deux fiches coïncident.
        for menage in Menage.objects.all():
            self.assertEqual(menage.date_soumission, datetime(2026, 8, 3, 10, tzinfo=timezone.utc))

    def test_question_non_posee_differente_de_non(self):
        self._importer(self.LIGNE)

        self.assertIsNone(Membre.objects.get().scolarise)

    def test_menage_de_quarante_personnes(self):
        """Le formulaire accepte jusqu'à 40 membres : aucun ne doit se perdre."""
        membres = {f"membre_{i}_nom_complet": f"Membre {i}" for i in range(1, 41)}
        self._importer({**self.LIGNE, **membres})

        self.assertEqual(Membre.objects.count(), 40)

    def test_ligne_inexploitable_ignoree_les_autres_importees(self):
        affichage = self._importer(
            {**self.LIGNE, "submission_id": "1", "latitude": "abc"},
            {**self.LIGNE, "submission_id": "2", "commune_code": "INCONNUE"},
            {**self.LIGNE, "submission_id": "3", "latitude": "13,65"},
        )

        self.assertEqual(list(Menage.objects.values_list("submission_id", flat=True)), ["3"])
        self.assertIn("Ligne 2 ignorée", affichage)
        self.assertIn("commune inconnue « INCONNUE »", affichage)
        self.assertIn("1 ménage(s) créé(s), 0 mis à jour, 2 ignoré(s)", affichage)

    def test_reimport_met_a_jour_sans_dupliquer(self):
        self._importer(self.LIGNE)
        affichage = self._importer({**self.LIGNE, "nom_chef": "Abdoullaye"})

        menage = Menage.objects.get()
        self.assertEqual((menage.nom_chef, menage.nom_normalise), ("Abdoullaye", "abdou"))
        self.assertEqual(menage.membres.count(), 1)
        self.assertIn("1 mis à jour", affichage)

    def test_numeros_compares_sans_leurs_separateurs(self):
        self._importer({**self.LIGNE, "num_piece": "NE-2019-4471", "telephone": "96 12 34 56"})

        menage = Menage.objects.get()
        self.assertEqual((menage.num_piece, menage.telephone), ("NE20194471", "96123456"))


class VuesTests(TestCase):
    """Les deux écrans, sur le jeu de démonstration."""

    fixtures = ["communes"]

    @classmethod
    def setUpTestData(cls):
        call_command("importer_kobo", settings.BASE_DIR / "demo" / "menages_demo.csv",
                     stdout=io.StringIO())
        rapprocher_menages()
        cls.paire = PaireSuspecte.objects.first()
        cls.adresse = reverse("registre:arbitrage", args=[cls.paire.pk])

    def test_liste_et_filtre(self):
        liste = reverse("registre:liste_paires")
        self.assertContains(self.client.get(liste), "Arbitrer", count=2)
        self.assertContains(self.client.get(liste, {"statut": "doublon_confirme"}),
                            "Aucune paire suspecte")

    def test_liste_longue_decoupee_en_pages(self):
        for i in range(12):
            menage = Menage(submission_id=f"copie-{i}", nom_chef="Hama", prenom_chef="Issa",
                            sexe="M", commune_id="NE006008004")
            renseigner_champs_derives(menage)
            menage.save()
        rapprocher_menages()  # 66 paires de plus

        reponse = self.client.get(reverse("registre:liste_paires"), {"page": 2})

        self.assertContains(reponse, "Page 2 sur 2 — 68 paires")
        self.assertContains(reponse, "Arbitrer", count=18)

    def test_arbitrage_change_la_paire_jamais_les_menages(self):
        menages_avant = list(Menage.objects.order_by("pk").values())

        reponse = self.client.post(self.adresse, {"action": "doublon_confirme", "arbitre_par": "SUP-01"})

        self.assertRedirects(reponse, reverse("registre:liste_paires"))
        self.paire.refresh_from_db()
        self.assertEqual(self.paire.statut, PaireSuspecte.Statut.DOUBLON_CONFIRME)
        self.assertEqual(self.paire.arbitre_par, "SUP-01")
        self.assertIsNotNone(self.paire.date_arbitrage)
        self.assertEqual(list(Menage.objects.order_by("pk").values()), menages_avant)

    def test_a_revoir_remet_la_paire_en_attente(self):
        self.client.post(self.adresse, {"action": "menages_distincts", "arbitre_par": "SUP-01"})
        self.client.post(self.adresse, {"action": "a_revoir", "arbitre_par": "SUP-02"})

        self.paire.refresh_from_db()
        self.assertEqual(self.paire.statut, PaireSuspecte.Statut.EN_ATTENTE)

    def test_arbitrage_refuse_sans_identifiant_ou_action_inconnue(self):
        for envoi in ({"action": "doublon_confirme"}, {"action": "fusionner", "arbitre_par": "SUP-01"}):
            self.client.post(self.adresse, envoi)
            self.paire.refresh_from_db()
            self.assertEqual(self.paire.statut, PaireSuspecte.Statut.EN_ATTENTE)

    def test_nourrisson_affiche_avec_son_age(self):
        Membre.objects.create(menage=self.paire.menage_a, rang=9, nom_complet="Bébé",
                              lien_parente="fils", sexe="M", age=0)

        reponse = self.client.get(self.adresse)

        self.assertContains(reponse, "0 ans")
        self.assertNotContains(reponse, "âge inconnu")
