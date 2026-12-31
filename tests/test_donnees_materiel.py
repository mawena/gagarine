"""Tests des textes et séries des pages Matériel, sans GTK."""
import json
import unittest
from pathlib import Path

from gagarine.indicateur import logique as L
from gagarine.interface import donnees_materiel as dm

DOSSIER = Path(__file__).parent / 'donnees_interface'
M = json.loads((DOSSIER / 'materiel.json').read_text())
PROGRAMMES = json.loads((DOSSIER / 'programmes.json').read_text())
VEILLE = {'id': 'x', 'nom': 'NVIDIA X', 'endormie': True, 'pilote': 'nvidia'}


class TestTextes(unittest.TestCase):
    def test_durees(self):
        self.assertEqual([dm.duree(s) for s in (None, 720, 11100, 4 * 86400 + 7300)], [None, '12 min', '3 h 05', '4 j 2 h'])

    def test_echelles(self):
        self.assertEqual(dm.haut_echelle(0), 10 * 1024)
        self.assertEqual(dm.haut_echelle(14 * 1024 ** 2), 20 * 1024 ** 2)
        self.assertEqual(dm.haut_echelle(1000 * 1024 ** 2), 1024 ** 3)
        self.assertEqual([dm.haut_rond(v) for v in (0, 38, 65, 100)], [10, 50, 100, 100])

    def test_ventilateurs(self):
        self.assertEqual([dm.nom_ventilateur(n) for n in ('cpu fan', 'gpu_fan', 'fan', 'boitier')],
                         ['Ventilateur processeur', 'Ventilateur carte graphique', 'Ventilateur', 'Ventilateur boitier'])

    def test_cache(self):
        self.assertEqual([dm.cache(x) for x in ('8192K', None, 'x')], ['8,0 Mo', None, None])

    def test_natures(self):
        self.assertIn('ne la réveille pas', dm.nature_gpu(VEILLE))
        self.assertIn('nouveau', dm.nature_gpu({'pilote': 'nouveau'}))
        self.assertIsNone(dm.nature_gpu(M['gpus'][0]))


class TestExemple(unittest.TestCase):
    def test_fiches(self):
        """Toutes les fiches se remplissent : des couples (étiquette, texte ou None), sans étiquette en double."""
        fiches = ([dm.fiche_gpu(g) for g in M['gpus'] + [VEILLE]] + [dm.fiche_disque(d) for d in M['disques']] +
                  [dm.fiche_reseau(r) for r in M['reseau']] + [dm.fiche_batterie(b) for b in M['batteries']] +
                  [dm.fiche_memoire(M['memoire']), dm.fiche_memoire({}), dm.fiche_processeur(None, None, None, None),
                   dm.fiche_processeur(M['processeur'], {'charge': [1, 2, 3]}, M['ventilateurs'], M['allume_depuis_s'])])
        for f in fiches:
            self.assertEqual(len(f), len({k for k, _ in f}), f)
            self.assertTrue(all(v is None or isinstance(v, str) and v for _, v in f), f)

    def test_releves(self):
        r = dm.releves(dict(M, gpus=M['gpus'] + [VEILLE]))
        self.assertEqual(r['gpu:x:utilisation'], 0)       # une carte qui dort ne travaille pas : la courbe retombe
        self.assertTrue(all(isinstance(v, (int, float)) for v in r.values()))

    def test_tuiles_et_compteurs(self):
        t = dm.tuiles(M)
        self.assertEqual([x[1] for x in t], ['gpu', 'gpu', 'disques', 'reseau', 'reseau', 'batterie'])
        self.assertEqual(dm.tuiles(dict(M, gpus=[VEILLE]))[0][4], 'En veille')
        self.assertEqual(dm.compteurs(M, 23.4)['processeur'], '23 %')
        self.assertEqual(dm.compteurs(dict(M, gpus=[VEILLE], batteries=[]))['gpu'], 'veille')
        self.assertEqual(set(dm.compteurs(None).values()), {None})

    def test_programmes(self):
        p = dm.programmes_gpu(PROGRAMMES)
        self.assertTrue(p)
        self.assertEqual([x['gpu'] or 0 for x in p], sorted((x['gpu'] or 0 for x in p), reverse=True))
        self.assertEqual(dm.programmes_gpu(None), [])
        x = {'nom': 'Firefox', 'commande': '/usr/bin/firefox -P', 'utilisateur': 'alice', 'pid': 42}
        self.assertTrue(dm.correspond(x, 'fire ALICE') and dm.correspond(x, '42') and dm.correspond(x, ''))
        self.assertFalse(dm.correspond(x, 'fire bob'))


class TestIndicateur(unittest.TestCase):
    def test_etiquette(self):
        self.assertTrue(L.etiquette_barre(77, 23, 5).startswith(L.etiquette_barre(77, 23) + ' · GPU 5'))
        self.assertEqual(L.etiquette_barre(77, 23, None), L.etiquette_barre(77, 23))
        self.assertGreater(len(L.ETIQUETTE_LARGEUR_GPU), len(L.ETIQUETTE_LARGEUR))
        self.assertIn(' · GPU 5', L.tooltip(L.NORMAL, 0, 23, 5))

    def test_menu(self):
        menu = L.contenu_menu(50, None, None, gpus=M['gpus'])
        self.assertEqual([x for x in menu if x[0] == 'info' and ('NVIDIA' in x[1] or 'AMD' in x[1])], [('info', x) for x in L.lignes_gpu(M['gpus'])])
        self.assertEqual(L.contenu_menu(50, None, None, gpus=[]), L.contenu_menu(50, None, None))

    def test_utilisation(self):
        self.assertEqual(L.utilisation_gpu(M['gpus']), max(g['utilisation'] for g in M['gpus']))
        self.assertIsNone(L.utilisation_gpu([VEILLE]))
        self.assertIsNone(L.utilisation_gpu([]))


if __name__ == '__main__':
    unittest.main()
