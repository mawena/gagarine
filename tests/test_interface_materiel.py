"""Tests GTK des pages Matériel (sous Xvfb seulement, comme test_interface_gtk)."""
import importlib.util
import os
import signal
import subprocess
import unittest
from pathlib import Path

from tests.test_interface_gtk import FAUX, GTK, attendre

if GTK:
    from gi.repository import Adw

    from gagarine.interface import processus
    from gagarine.interface.fenetre import PAGES, PAGES_MATERIEL, Fenetre
    _spec = importlib.util.spec_from_file_location('captures', Path(__file__).parents[1] / 'scripts/captures.py')
    captures = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(captures)


@unittest.skipUnless(GTK, 'pas d\'affichage de test')
class TestPagesMateriel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id='io.github.mawena.GagarineTestMateriel')
        cls.app.register(None)

    def ouvrir(self, exemple=None):
        os.environ['GAGARINE_COMMANDE'], os.environ['FAUX_MODE'] = FAUX, 'normal'
        source = captures.SourceExemple()
        if exemple is not None:
            source.exemple = exemple
        f = Fenetre(self.app, source)
        self.addCleanup(lambda: (f.source.arreter(), f.destroy()))
        f.present()
        self.assertTrue(attendre(lambda: f.source.materiel is not None))
        return f

    def test_toutes_les_pages_s_ouvrent(self):
        f = self.ouvrir()
        self.assertEqual(len(PAGES), 12)
        for nom in PAGES_MATERIEL:
            f.aller_a(nom)
            self.assertTrue(attendre(f.pages[nom].get_mapped), nom)
        self.assertEqual(len(f.pages['gpu'].blocs), 2)
        self.assertEqual(len(f.pages['processeur'].coeurs), 16)

    def test_poste_sans_rien(self):
        f = self.ouvrir()
        vide = dict(f.source.exemple, gpus=[], disques=[], reseau=[], batteries=[], processeur=None, ventilateurs=[], secteur=None)
        for nom in PAGES_MATERIEL:
            f.aller_a(nom)
            f.source.appliquer_materiel(vide)
            attendre(lambda: False, 0.05)
        for nom in ('gpu', 'disques', 'reseau', 'batterie'):
            self.assertEqual(f.pages[nom].blocs, {})
            self.assertTrue(f.pages[nom].vide.get_visible(), nom)

    def test_carte_qui_s_endort(self):
        f = self.ouvrir()
        f.aller_a('gpu')
        gpus = [{k: g[k] for k in ('id', 'nom', 'vendeur', 'pilote', 'adresse', 'carte')} | {'endormie': True} for g in f.source.exemple['gpus']]
        f.source.appliquer_materiel(dict(f.source.exemple, gpus=gpus))
        self.assertEqual(len(f.pages['gpu'].blocs), 2)
        f.source.appliquer_materiel(f.source.exemple)

    # --- tableau des processus ---
    def tableau(self):
        f = self.ouvrir()
        f.aller_a('processus')
        page = f.pages['processus']
        self.assertTrue(attendre(lambda: page.tries.get_n_items() > 10))
        return f, page

    def valeurs(self, page, cle):
        return [page.tries.get_item(i).p[cle] for i in range(page.tries.get_n_items())]

    def test_tri_et_filtre(self):
        f, page = self.tableau()
        memoire = self.valeurs(page, 'memoire_mo')
        self.assertEqual(memoire, sorted(memoire, reverse=True))
        page.recherche.set_text('firefox')
        self.assertTrue(attendre(lambda: 0 < page.tries.get_n_items() < len(memoire)))
        self.assertIn(' sur ', page.compte.get_label())

    def test_mesure_seulement_quand_la_page_est_visible(self):
        f, page = self.tableau()
        self.assertIn('processus', f.source._demandeurs)
        f.aller_a('memoire')
        self.assertTrue(attendre(lambda: 'processus' not in f.source._demandeurs))

    def test_arret(self):
        """Seulement ses propres programmes, et jamais un autre programme qui aurait repris le même PID."""
        f, page = self.tableau()
        proc = subprocess.Popen(['sleep', '60'])
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
        p = dict(f.source.exemple_programmes[0], pid=proc.pid, nom='sleep', uid=os.getuid(), debut=processus.debut(proc.pid))
        autre = dict(p, uid=os.getuid() + 1, nom='autre', pid=1, debut=1)
        f.source.exemple_programmes = [p, autre]
        f.source.mesurer_programmes()
        for i in range(2):
            page.choix.set_selected(i)
            self.assertEqual(page.bouton_arreter.get_sensitive(), page.choisi()['nom'] == 'sleep')
        page.arreter(dict(p, debut='1'), signal.SIGKILL)
        with self.assertRaises(subprocess.TimeoutExpired):
            proc.wait(0.3)
        page.arreter(p, signal.SIGTERM)
        self.assertEqual(proc.wait(5), -signal.SIGTERM)


if __name__ == '__main__':
    unittest.main()
