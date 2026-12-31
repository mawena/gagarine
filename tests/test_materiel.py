"""Tests du moteur matériel (gagarine/materiel.py) sur un faux /sys et un faux /proc."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from gagarine import materiel as m

NVIDIA = ('00000000:01:00.0, NVIDIA GeForce RTX 2060 with Max-Q Design, 620.85.02, 46, 2890, 6144, 61, 38.40, 65.00, 1455, 2100, 1375, '
          '[N/A], 12, 0, 3, 8')
PMON = """# gpu         pid   type     sm    mem    enc    dec    jpg    ofa     fb   ccpm    command
# Idx           #    C/G      %      %      %      %      %      %     MB     MB    name
    0       2412     G      5      1      -      -      -      -    210      0    blender
    0       2412     C     30      4      -      -      -      -    900      0    blender
    0       3000     G      -      -      -      -      -      -      4      0    Xorg
    0          -     -      -      -      -      -      -      -      -      -    -
"""
PCI_IDS = """# commentaire
1002  Advanced Micro Devices, Inc. [AMD/ATI]
\t1636  Renoir [Radeon Vega Series / Radeon Vega Mobile Series]
\t\t1043 1f11  Une variante
10de  NVIDIA Corporation
\t1f12  TU106M [GeForce RTX 2060 Max-Q]
"""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.racine = Path(tmp.name)
        for d in ('proc', 'sys', 'udev'):
            (self.racine / d).mkdir()
        (self.racine / 'pci.ids').write_text(PCI_IDS)
        self.l = m.Lecteur(str(self.racine / 'proc'), str(self.racine / 'sys'), str(self.racine / 'udev'), (str(self.racine / 'pci.ids'),))

    def ecrire(self, base, **fichiers):
        """ecrire('sys/block/sda', size=8) ; « __ » dans un nom de fichier vaut « / »."""
        for nom, v in fichiers.items():
            f = self.racine / base / nom.replace('__', '/')
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f'{v}\n' if not isinstance(v, str) or not v.endswith('\n') else v)

    def carte(self, adresse, vendeur, modele, pilote=None, carte='card1', **fichiers):
        d = f'sys/bus/pci/devices/{adresse}'
        self.ecrire(d, **{'class': '0x030000', 'vendor': vendeur, 'device': modele}, **fichiers)
        (self.racine / d / 'drm' / carte).mkdir(parents=True, exist_ok=True)
        if pilote:
            cible = self.racine / 'sys/bus/pci/drivers' / pilote
            cible.mkdir(parents=True, exist_ok=True)
            (self.racine / d / 'driver').symlink_to(cible)


class TestAnalyses(unittest.TestCase):
    def test_nvidia(self):
        self.assertEqual(len(NVIDIA.split(', ')), len(m.CHAMPS_NVIDIA))
        c = m.analyser_nvidia(NVIDIA + '\n')['0000:01:00.0']
        self.assertEqual((c['utilization.gpu'], c['memory.total'], c['fan.speed']), (46, 6144, None))
        for vide in (None, '', 'No devices were found\n'):
            self.assertEqual(m.analyser_nvidia(vide), {})

    def test_pmon(self):
        self.assertEqual(m.analyser_pmon(PMON), {2412: (35.0, 1110.0), 3000: (0.0, 4.0)})
        self.assertEqual(m.analyser_pmon(None), {})

    def test_noms(self):
        lignes = PCI_IDS.splitlines(True)
        self.assertEqual(m.nom_carte('AMD', m.nom_pci(lignes, '0x1002', '0x1636')), 'AMD Radeon Vega Series')
        self.assertIsNone(m.nom_pci(lignes, '0x1002', '0x1f12'))       # ce modèle est à un autre fabricant
        self.assertIsNone(m.nom_pci(lignes, None, '0x1636'))
        self.assertEqual(m.nom_carte('Intel', None), 'Carte graphique Intel')
        self.assertEqual(m.nom_complet('xdg-desktop-por', '/usr/libexec/xdg-desktop-portal -v'), 'xdg-desktop-portal')
        self.assertEqual(m.nom_complet('Isolated Web Co', '/usr/lib/firefox'), 'Isolated Web Co')

    def test_frequences(self):
        self.assertEqual(m.analyser_frequences('0: 400Mhz *\n1: 1750Mhz \n'), (400, 1750))
        self.assertEqual(m.analyser_frequences(None), (None, None))

    def test_fdinfo(self):
        t = 'pos:\t0\ndrm-driver:\tamdgpu\ndrm-client-id:\t7\ndrm-pdev:\t0000:04:00.0\ndrm-engine-gfx:\t500 ns\ndrm-memory-vram:\t2048 KiB\n'
        self.assertEqual(m.analyser_fdinfo(t), ('7', '0000:04:00.0', {'gfx': 500}, 2 * m.Mo))
        self.assertIsNone(m.analyser_fdinfo('pos:\t0\n'))

    def test_montages(self):
        t = ('/dev/sda2 / ext4 rw 0 0\n/dev/sda2 /var/snap ext4 rw 0 0\n/dev/loop3 /snap/x squashfs ro 0 0\ntmpfs /run tmpfs rw 0 0\n')
        self.assertEqual([x[:2] for x in m.analyser_montages(t)], [('/dev/sda2', '/')])

    def test_barrettes(self):
        t = ('E:MEMORY_DEVICE_0_SIZE=8589934592\nE:MEMORY_DEVICE_0_TYPE=DDR4\nE:MEMORY_DEVICE_0_SPEED_MTS=3200\n'
             'E:MEMORY_DEVICE_0_MANUFACTURER=Unknown\nE:MEMORY_DEVICE_1_LOCATOR=DIMM 1\n')
        b, = m.analyser_barrettes(t)           # l'emplacement vide est omis
        self.assertEqual((b['taille_mo'], b['type'], b['vitesse_mts'], b['fabricant']), (8192, 'DDR4', 3200, None))
        self.assertEqual(m.analyser_barrettes(None), [])

    def test_textes(self):
        self.assertEqual(m.octets(1536), '1,5 Ko')
        self.assertEqual(m.octets(None), '—')
        g = {'nom': 'Carte', 'utilisation': 12.0, 'temperature_c': 54, 'puissance_w': 32}
        self.assertEqual(m.ligne_gpu(g), 'Carte : 12 % · 54 °C · 32 W')
        self.assertEqual(m.ligne_gpu({'nom': 'Carte', 'endormie': True}), 'Carte : en veille')
        self.assertIn('nouveau', m.ligne_gpu({'nom': 'Carte', 'pilote': 'nouveau'}))

    def test_carte_principale(self):
        a, b, dort = {'id': 'a', 'utilisation': 5}, {'id': 'b', 'utilisation': 40}, {'id': 'c', 'endormie': True}
        self.assertEqual(m.carte_principale([dort, a, b])['id'], 'b')
        self.assertEqual(m.carte_principale([dort])['id'], 'c')
        self.assertIsNone(m.carte_principale([]))
        self.assertIsNone(m.carte_principale(None))


class TestSondeNvidia(unittest.TestCase):
    def test_carte_endormie_jamais_reveillee(self):
        s = m.SondeNvidia(presente=True)
        self.assertFalse(s.a_lire(0, eveillee=False))
        self.assertTrue(s.a_lire(0))
        self.assertFalse(m.SondeNvidia(presente=False).a_lire(0))

    def test_ralentit_au_repos_et_repart(self):
        s = m.SondeNvidia(2, 20, presente=True)
        repos = NVIDIA.replace(', 46,', ', 0,', 1)
        for t in range(m.REPOS_NVIDIA):
            s.noter(t, repos)
        self.assertFalse(s.a_lire(10))
        self.assertTrue(s.a_lire(30))
        s.noter(30, NVIDIA)
        self.assertTrue(s.a_lire(32))

    def test_champs_refuses_par_un_vieux_pilote(self):
        s = m.SondeNvidia(presente=True)
        s.noter(0, None)
        self.assertIs(s.champs, m.CHAMPS_NVIDIA_ANCIENS)
        self.assertTrue(s.a_lire(0))             # nouvel essai tout de suite
        s.noter(0, None)
        self.assertFalse(s.a_lire(5))            # puis de loin en loin
        self.assertEqual(s.cartes, {})


class TestCartes(Base):
    def test_amd(self):
        self.carte('0000:04:00.0', '0x1002', '0x1636', 'amdgpu', gpu_busy_percent=21, mem_info_vram_used=455 * m.Mo,
                   mem_info_vram_total=512 * m.Mo, pp_dpm_sclk='0: 400Mhz *\n1: 1750Mhz \n', hwmon__hwmon3__temp1_input=44000,
                   hwmon__hwmon3__power1_average=5000000)
        g, = m.Cartes(self.l).mesurer(0)
        self.assertEqual((g['nom'], g['utilisation'], g['memoire_utilisee_mo'], g['temperature_c'], g['puissance_w'], g['frequence_max_mhz']),
                         ('AMD Radeon Vega Series', 21, 455, 44, 5, 1750))

    def test_nvidia_avec_et_sans_reponse(self):
        self.carte('0000:01:00.0', '0x10de', '0x1f12', 'nvidia')
        c = m.Cartes(self.l)
        g, = c.mesurer(0)
        self.assertEqual((g['nom'], g.get('utilisation')), ('NVIDIA GeForce RTX 2060 Max-Q', None))
        g, = c.mesurer(1, m.analyser_nvidia(NVIDIA))
        self.assertEqual((g['utilisation'], g['puissance_w'], g['lien']), (46, 38.4, 'PCIe 3.0 ×8'))
        self.assertTrue(c.nvidia_eveillee())

    def test_carte_en_veille(self):
        self.carte('0000:01:00.0', '0x10de', '0x1f12', 'nvidia', power__runtime_status='suspended')
        c = m.Cartes(self.l)
        g, = c.mesurer(0, m.analyser_nvidia(NVIDIA))
        self.assertTrue(g['endormie'])
        self.assertNotIn('utilisation', g)       # pas de vieille mesure
        self.assertFalse(c.nvidia_eveillee())

    def test_intel_deduit_du_repos(self):
        self.carte('0000:00:02.0', '0x8086', '0x46a6', 'i915', drm__card1__gt__gt0__rc6_residency_ms=1000, drm__card1__gt_act_freq_mhz=300)
        c = m.Cartes(self.l)
        self.assertIsNone(c.mesurer(10)[0]['utilisation'])
        self.ecrire('sys/bus/pci/devices/0000:00:02.0', drm__card1__gt__gt0__rc6_residency_ms=2500)
        g, = c.mesurer(12)                       # 1,5 s de repos sur 2 s
        self.assertEqual((g['utilisation'], g['frequence_mhz']), (25.0, 300))

    def test_ignore_le_reste(self):
        self.carte('0000:00:01.0', '0x1af4', '0x1050', 'virtio-pci')       # machine virtuelle
        self.ecrire('sys/bus/pci/devices/0000:00:03.0', **{'class': '0x020000', 'vendor': '0x8086'})
        self.assertEqual(m.Cartes(self.l).mesurer(0), [])


class TestDisquesReseau(Base):
    def test_debits_et_activite(self):
        self.ecrire('sys/block/nvme0n1', size=2000, stat='0 0 100 0 0 0 200 0 0 1000 0', removable=0, queue__rotational=0, device__model='Modèle X')
        self.ecrire('sys/block/loop0', size=8, stat='0 0 0 0 0 0 0 0 0 0 0')
        d = m.Disques(self.l)
        a, = d.mesurer(0)
        self.assertEqual((a['nom'], a['type'], a['lecture_o_s'], a['activite']), ('Modèle X', 'SSD NVMe', None, None))
        self.ecrire('sys/block/nvme0n1', stat='0 0 300 0 0 0 200 0 0 2000 0')
        a, = d.mesurer(2)
        self.assertEqual((a['lecture_o_s'], a['ecriture_o_s'], a['activite']), (200 * 512 / 2, 0, 50.0))

    def test_volume_chiffre_rattache_a_son_disque(self):
        sys = self.racine / 'sys'
        (sys / 'devices/nvme0n1/nvme0n1p3').mkdir(parents=True)
        (sys / 'devices/nvme0n1/nvme0n1p3/partition').write_text('3')
        (sys / 'devices/dm-0/slaves/nvme0n1p3').mkdir(parents=True)
        for d in ('class/block', 'dev/block'):
            (sys / d).mkdir(parents=True)
        for nom, cible in (('nvme0n1p3', 'devices/nvme0n1/nvme0n1p3'), ('dm-0', 'devices/dm-0'), ('nvme0n1', 'devices/nvme0n1')):
            (sys / 'class/block' / nom).symlink_to(sys / cible)
        (sys / 'dev/block/253:0').symlink_to(sys / 'devices/dm-0')
        self.assertEqual(self.l.disque_de('253:0'), ['nvme0n1'])
        self.assertEqual(self.l.disque_de('9:9'), [])

    def test_reseau(self):
        for nom, type_ in (('eth9', 'device'), ('wlan9', 'wireless'), ('tun9', 'tun_flags'), ('docker9', 'bridge')):
            self.ecrire(f'sys/class/net/{nom}', operstate='up' if nom != 'eth9' else 'down', statistics__rx_bytes=1000, statistics__tx_bytes=0)
            (self.racine / 'sys/class/net' / nom / type_).mkdir()
        r = m.Reseau(self.l)
        r.mesurer(0)
        self.ecrire('sys/class/net/wlan9', statistics__rx_bytes=5000)
        res = r.mesurer(2)
        self.assertEqual([(x['id'], x['type'], x['connectee']) for x in res],
                         [('wlan9', 'Wi-Fi', True), ('tun9', 'VPN', True), ('eth9', 'Ethernet', False)])
        self.assertEqual(res[0]['reception_o_s'], 2000)


class TestBatterieProcesseur(Base):
    def test_batterie(self):
        self.ecrire('sys/class/power_supply/BAT0', type='Battery', status='Discharging', capacity=63, energy_now=40000000, energy_full=60000000,
                    energy_full_design=75000000, power_now=20000000, charge_control_end_threshold=80)
        self.ecrire('sys/class/power_supply/souris', type='Battery', scope='Device', capacity=10)
        self.ecrire('sys/class/power_supply/AC0', type='Mains', online=0)
        b, = m.lire_batteries(self.l)
        self.assertEqual((b['charge'], b['sante'], b['reste_s'], b['limite'], b['puissance_w']), (63, 80.0, 7200, 80, 20))
        self.assertIs(m.sur_secteur(self.l), False)

    def test_poste_vide(self):
        """Rien de lisible (conteneur, machine virtuelle) : un objet complet, aucune exception, une sortie texte."""
        x = m.Echantillonneur(self.l).mesurer()
        self.assertEqual((x['gpus'], x['disques'], x['reseau'], x['batteries'], x['secteur']), ([], [], [], [], None))
        self.assertIsInstance(m.texte_materiel(x), str)
        json.dumps(x)


class TestProgrammes(Base):
    def stat(self, pid, ticks, debut=500, ppid=1):
        champs = ['S', ppid] + [0] * 9 + [ticks, 0] + [0] * 6 + [debut, 0, 256] + [0] * 10
        self.ecrire(f'proc/{pid}', stat=f'{pid} (un (drôle) de nom) ' + ' '.join(map(str, champs)), cmdline='prog\0-x\0',
                    io='read_bytes: 0\nwrite_bytes: 4096\n')

    def setUp(self):
        super().setUp()
        self.p = m.Programmes(self.l, hz=100, page=4096, coeurs=4, nom_utilisateur=lambda _u: 'alice')

    def test_mesure(self):
        self.stat(42, 0)
        self.stat(43, 0, ppid=2)                # fil du noyau : omis
        a, = self.p.mesurer(0)
        self.assertEqual((a['pid'], a['nom'], a['commande'], a['memoire_mo'], a['cpu']), (42, 'un (drôle) de nom', 'prog -x', 1.0, 0.0))
        self.stat(42, 200)
        a, = self.p.mesurer(2, {42: (35.0, 1110.0)})
        self.assertEqual((a['cpu'], a['gpu'], a['gpu_mo'], a['ecriture_o_s']), (25.0, 35.0, 1110.0, 0))

    def test_pid_repris_par_un_autre_programme(self):
        self.stat(42, 9000)
        self.p.mesurer(0)
        self.stat(42, 10, debut=800)
        a, = self.p.mesurer(2)
        self.assertEqual((a['cpu'], a['debut']), (0.0, '800'))

    def test_carte_graphique_par_fdinfo(self):
        self.stat(42, 0)
        t = 'drm-client-id:\t7\ndrm-pdev:\t0000:04:00.0\ndrm-engine-gfx:\t%d ns\ndrm-memory-vram:\t2048 KiB\n'
        with mock.patch.object(self.l, 'fdinfo', return_value=[t % 0] * 2):
            self.p.mesurer(0)
        with mock.patch.object(self.l, 'fdinfo', return_value=[t % 10 ** 9] * 2):      # même contexte sur deux descripteurs
            a, = self.p.mesurer(2)
        self.assertEqual((a['gpu'], a['gpu_mo']), (50.0, 2.0))


class TestCommandes(unittest.TestCase):
    EXEMPLE = json.loads((Path(__file__).parent / 'donnees_interface/materiel.json').read_text())

    def lancer(self, nom, *args):
        sortie, erreur = io.StringIO(), io.StringIO()
        with mock.patch.object(m, 'mesure_directe', return_value=self.EXEMPLE), redirect_stdout(sortie), redirect_stderr(erreur):
            return m.COMMANDES[nom](list(args), None), sortie.getvalue()

    def test_gpu(self):
        code, sortie = self.lancer('gpu')
        self.assertEqual(code, 0)
        self.assertIn('RTX 2060', sortie)
        self.assertEqual(json.loads(self.lancer('gpu', '--json')[1]), self.EXEMPLE['gpus'])

    def test_materiel(self):
        code, sortie = self.lancer('materiel')
        self.assertEqual(code, 0)
        for titre in ('Cartes graphiques', 'Disques', 'Réseau', 'Batterie', 'Mémoire'):
            self.assertIn(titre + '\n', sortie)
        self.assertEqual(self.lancer('materiel', '--bidule')[0], 2)

    def test_mesure_directe_reelle(self):
        """Sur le poste qui lance les tests, quel qu'il soit : tout se sérialise."""
        x = m.mesure_directe(duree=0.05, sonde=m.SondeNvidia(presente=False))
        self.assertGreater(x['memoire']['total_mo'], 0)
        json.dumps(x)
        self.assertTrue(any(p['pid'] == os.getpid() for p in m.Programmes(m.Lecteur()).mesurer(0)))


if __name__ == '__main__':
    unittest.main()
