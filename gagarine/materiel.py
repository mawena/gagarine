"""Le matériel (1.6.0) : cartes graphiques, disques, réseau, batterie, détails de la mémoire et du processeur, programmes.

Même construction que `processeur` : des fonctions pures lisent des textes, `Lecteur` donne accès à `/proc`, `/sys` et
`/run/udev` (racines remplaçables par les tests), `Echantillonneur` garde le relevé précédent pour calculer des débits.

L'interface et les commandes `gagarine materiel` et `gagarine gpu` s'en servent ; le service, lui, ne mesure rien de tout
cela et reste léger. Rien ici ne demande de droits particuliers.

Carte graphique qui dort : lire une carte NVIDIA par `nvidia-smi` la réveille, et la relire sans cesse l'empêche de se
rendormir. `SondeNvidia` ne l'interroge donc jamais quand le noyau la dit en veille, et espace ses lectures quand elle ne
fait rien. Même prudence pour les autres cartes, lues dans /sys.
"""
import fcntl
import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time

from gagarine import processeur as pr

DUREE_DIRECTE_S = 0.8        # durée d'une mesure prise par une commande
SECTEUR = 512                # /sys/block/*/stat compte toujours en secteurs de 512 octets
Mo = 1024 * 1024
VENDEURS_GPU = {'0x10de': 'NVIDIA', '0x1002': 'AMD', '0x8086': 'Intel'}
DELAI_NVIDIA_S = 4           # au-delà, nvidia-smi est abandonné
REPOS_NVIDIA = 3             # lectures à vide de suite avant d'espacer
CHAMPS_NVIDIA = ('pci.bus_id', 'name', 'driver_version', 'utilization.gpu', 'memory.used', 'memory.total', 'temperature.gpu',
                 'power.draw', 'power.limit', 'clocks.gr', 'clocks.max.gr', 'clocks.mem', 'fan.speed', 'utilization.encoder',
                 'utilization.decoder', 'pcie.link.gen.current', 'pcie.link.width.current')
CHAMPS_NVIDIA_ANCIENS = CHAMPS_NVIDIA[:12]      # vieux pilotes : une clé inconnue fait échouer toute la commande

AIDE_COMMANDES = ('  materiel [--json]              cartes graphiques, disques, réseau, batterie et mémoire en détail\n'
                  '  gpu [--json]                   utilisation, mémoire vidéo et température des cartes graphiques\n')


# ======================================================================================================================
# Lectures
# ======================================================================================================================
class Lecteur(pr.Lecteur):
    """Lectures du système ; `udev` et `pci_ids` s'ajoutent à /proc et /sys."""

    def __init__(self, proc='/proc', sys='/sys', udev='/run/udev/data', pci_ids=('/usr/share/misc/pci.ids',
                                                                                  '/usr/share/hwdata/pci.ids')):
        super().__init__(proc, sys)
        self.udev, self.pci_ids = udev, pci_ids

    def chemin(self, *rel):
        return os.path.join(self.sys, *rel)

    def valeur(self, *rel):
        """Texte d'un fichier de /sys, sans espaces autour, ou None (absent, illisible ou vide)."""
        t = self.texte_sys(os.path.join(*rel))
        return (t.strip() or None) if t else None

    def nombre(self, *rel, diviseur=1):
        """Nombre d'un fichier de /sys, ou None."""
        try:
            n = float(self.valeur(*rel))
        except (TypeError, ValueError):
            return None
        n /= diviseur
        return int(n) if diviseur == 1 and n == int(n) else n

    def existe(self, *rel):
        return os.path.exists(self.chemin(*rel))

    def nom_lien(self, *rel):
        """Dernier élément de la cible d'un lien (pilote d'un périphérique), ou None."""
        c = self.chemin(*rel)
        return os.path.basename(os.path.realpath(c)) if os.path.exists(c) else None

    def texte_udev(self, nom):
        return self._lire(os.path.join(self.udev, nom))

    def espace(self, montage):
        """(total, utilisé, libre pour l'utilisateur) en octets d'un système de fichiers, ou None."""
        try:
            s = os.statvfs(montage)
        except OSError:
            return None
        return s.f_blocks * s.f_frsize, (s.f_blocks - s.f_bfree) * s.f_frsize, s.f_bavail * s.f_frsize

    def numero(self, peripherique):
        """« majeur:mineur » d'un fichier de /dev, ou None."""
        try:
            r = os.stat(peripherique).st_rdev
        except OSError:
            return None
        return f'{os.major(r)}:{os.minor(r)}'

    def disque_de(self, numero):
        """Noms des disques entiers qui portent un périphérique bloc : une partition rend son disque, un volume LVM, chiffré
        ou RAID rend les disques placés dessous."""
        reel = os.path.realpath(self.chemin('dev/block', numero))
        if not os.path.isdir(reel):
            return []
        if os.path.exists(os.path.join(reel, 'partition')):
            return [os.path.basename(os.path.dirname(reel))]
        return self._sous(os.path.basename(reel))

    def _sous(self, nom, vus=()):
        dessous = [n for n in self.lister_sys(f'class/block/{nom}/slaves') if n not in vus]
        if not dessous:
            return [os.path.basename(os.path.dirname(os.path.realpath(self.chemin('class/block', nom))))
                    if self.existe('class/block', nom, 'partition') else nom]
        res = []
        for d in dessous:
            res += [x for x in self._sous(d, (*vus, nom)) if x not in res]
        return res

    def adresse_ipv4(self, interface):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack('256s', interface.encode()[:15]))    # SIOCGIFADDR
            return socket.inet_ntoa(r[20:24])
        except OSError:
            return None

    def fdinfo(self, pid):
        """Textes de /proc/PID/fdinfo pour les descripteurs ouverts sur une carte graphique (/dev/dri)."""
        dossier = os.path.join(self.proc, str(pid), 'fd')
        textes = []
        try:
            noms = os.listdir(dossier)
        except OSError:
            return textes
        for n in noms:
            try:
                if not os.readlink(os.path.join(dossier, n)).startswith('/dev/dri/'):
                    continue
            except OSError:
                continue
            t = self._lire(os.path.join(self.proc, str(pid), 'fdinfo', n))
            if t:
                textes.append(t)
        return textes


def nom_pci(textes_lignes, vendeur, modele):
    """Nom d'un périphérique dans pci.ids (« Renoir [Radeon Vega Series] »), ou None. vendeur, modele : « 0x10de »."""
    v, m = (vendeur or '').removeprefix('0x').lower(), (modele or '').removeprefix('0x').lower()
    if not v or not m:
        return None
    dedans = False
    for ligne in textes_lignes:
        if ligne.startswith('#') or not ligne.strip():
            continue
        if not ligne.startswith('\t'):
            if dedans:
                return None
            dedans = ligne[:4].lower() == v
        elif dedans and not ligne.startswith('\t\t') and ligne[1:5].lower() == m:
            return ligne[5:].strip()
    return None


def nom_carte(vendeur, brut):
    """Nom lisible : le nom commercial entre crochets, sans variantes, précédé de la marque."""
    if not brut:
        return f'Carte graphique {vendeur}'.strip()
    m = re.search(r'\[([^\]]+)\]', brut)
    nom = (m[1] if m else brut).split(' / ')[0].strip()
    return nom if nom.lower().startswith(vendeur.lower()) else f'{vendeur} {nom}'


# ======================================================================================================================
# NVIDIA : nvidia-smi
# ======================================================================================================================
def adresse_courte(bus):
    """« 00000000:01:00.0 » -> « 0000:01:00.0 »."""
    return bus.strip().lower()[-12:]


def _nombre_ou_rien(texte):
    try:
        return float(texte)
    except ValueError:
        return None       # « [N/A] », « [Not Supported] »


def analyser_nvidia(texte, champs=CHAMPS_NVIDIA):
    """{adresse PCI: {champ: valeur}} d'après la sortie CSV de nvidia-smi ; une valeur « [N/A] » vaut None."""
    cartes = {}
    for ligne in (texte or '').splitlines():
        v = [c.strip() for c in ligne.split(',')]
        if len(v) != len(champs):
            continue
        carte = {c: (x if c in ('pci.bus_id', 'name', 'driver_version') else _nombre_ou_rien(x)) for c, x in zip(champs, v)}
        cartes[adresse_courte(carte['pci.bus_id'])] = carte
    return cartes


def analyser_pmon(texte):
    """{pid: (% de la carte, Mo de mémoire vidéo)} d'après `nvidia-smi pmon -c 1 -s um` ; les colonnes sont lues par leur
    nom, car elles changent d'un pilote à l'autre."""
    colonnes, res = None, {}
    for ligne in (texte or '').splitlines():
        mots = ligne.lstrip('#').split()
        if ligne.startswith('#'):
            if 'pid' in mots:
                colonnes = mots
            continue
        if not colonnes or len(mots) < len(colonnes):
            continue
        v = dict(zip(colonnes, mots))
        if not v['pid'].isdigit():
            continue
        pct, mem = _nombre_ou_rien(v.get('sm', '-')) or 0.0, _nombre_ou_rien(v.get('fb', '-')) or 0.0
        ancien = res.get(int(v['pid']), (0.0, 0.0))
        res[int(v['pid'])] = (ancien[0] + pct, ancien[1] + mem)
    return res


class SondeNvidia:
    """Décide quand interroger nvidia-smi, et garde la dernière réponse. L'appel lui-même est fait par l'appelant : bloquant
    dans une commande, asynchrone dans l'interface."""

    def __init__(self, pas=2.0, pas_repos=20.0, presente=None):
        self.presente = shutil.which('nvidia-smi') is not None if presente is None else presente
        self.pas, self.pas_repos = pas, pas_repos
        self.champs = CHAMPS_NVIDIA
        self.cartes = {}
        self.vides = 0
        self.dernier = None

    def commande(self):
        return ['nvidia-smi', '--query-gpu=' + ','.join(self.champs), '--format=csv,noheader,nounits']

    def a_lire(self, instant, eveillee=True):
        """Faut-il lancer la commande ? Jamais si la carte dort ; moins souvent si elle ne fait rien, pour la laisser dormir."""
        if not self.presente or not eveillee:
            return False
        pas = self.pas_repos if self.vides >= REPOS_NVIDIA else self.pas
        return self.dernier is None or instant - self.dernier >= pas - 0.2

    def noter(self, instant, texte):
        """Réponse de nvidia-smi (None : échec)."""
        self.dernier = instant
        cartes = analyser_nvidia(texte, self.champs)
        if not cartes:
            self.cartes = {}
            if self.champs is CHAMPS_NVIDIA:
                self.champs, self.dernier = CHAMPS_NVIDIA_ANCIENS, None       # on retente avec les champs d'origine
            else:
                self.vides = REPOS_NVIDIA
            return
        self.cartes = cartes
        self.vides = 0 if any(c.get('utilization.gpu') for c in cartes.values()) else self.vides + 1

    def lire(self, instant, eveillee=True):
        """Version bloquante, pour les commandes."""
        while self.a_lire(instant, eveillee):
            avant = self.champs
            try:
                r = subprocess.run(self.commande(), capture_output=True, text=True, timeout=DELAI_NVIDIA_S)
                texte = r.stdout if r.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                texte = None
            self.noter(instant, texte)
            if self.champs is avant:
                break


# ======================================================================================================================
# Cartes graphiques
# ======================================================================================================================
class Cartes:
    """Les cartes graphiques PCI du poste et leurs mesures."""

    def __init__(self, lecteur):
        self.l = lecteur
        self.fixes = None
        self.repos = {}             # adresse -> (instant, ms passées au repos) : Intel

    def trouver(self):
        """[{id, vendeur, nom, pilote, adresse, dossier, carte}] ; intégrée ou dédiée, dans l'ordre du bus."""
        if self.fixes is not None:
            return self.fixes
        self.fixes = []
        for adresse in self.l.lister_sys('bus/pci/devices'):
            d = f'bus/pci/devices/{adresse}'
            if not (self.l.valeur(d, 'class') or '').startswith('0x03'):
                continue
            vendeur = VENDEURS_GPU.get(self.l.valeur(d, 'vendor'))
            if vendeur is None:                    # carte vidéo d'une machine virtuelle : rien à mesurer
                continue
            drm = next((c for c in self.l.lister_sys(f'{d}/drm') if c.startswith('card')), None)
            self.fixes.append({'id': adresse, 'vendeur': vendeur, 'nom': self._nom(d, vendeur), 'carte': drm,
                               'pilote': self.l.nom_lien(d, 'driver'), 'adresse': adresse, 'dossier': d})
        return self.fixes

    def _nom(self, d, vendeur):
        for chemin in self.l.pci_ids:
            try:
                with open(chemin, encoding='utf-8', errors='replace') as f:
                    return nom_carte(vendeur, nom_pci(f, self.l.valeur(d, 'vendor'), self.l.valeur(d, 'device')))
            except OSError:
                continue
        return nom_carte(vendeur, None)

    def endormie(self, carte):
        return self.l.valeur(carte['dossier'], 'power/runtime_status') in ('suspended', 'suspending')

    def nvidia_eveillee(self):
        """Une carte NVIDIA est-elle là, avec le pilote NVIDIA, et réveillée ?"""
        return any(c['pilote'] == 'nvidia' and not self.endormie(c) for c in self.trouver())

    def mesurer(self, instant, nvidia=None):
        res = []
        for c in self.trouver():
            obj = {k: v for k, v in c.items() if k != 'dossier'}
            obj['endormie'] = self.endormie(c)
            if not obj['endormie']:
                if c['pilote'] == 'nvidia':
                    obj.update(self._nvidia((nvidia or {}).get(c['adresse'])))
                elif c['pilote'] in ('i915', 'xe'):
                    obj.update(self._intel(c, instant))
                else:
                    obj.update(self._sysfs(c))
                obj.setdefault('lien', lien_pcie(self.l, c['dossier']))
            res.append(obj)
        return res

    @staticmethod
    def _nvidia(v):
        if not v:
            return {}
        gen, voies = v.get('pcie.link.gen.current'), v.get('pcie.link.width.current')
        res = {'nom': v['name'] if v['name'].startswith('NVIDIA') else f'NVIDIA {v["name"]}', 'version_pilote': v['driver_version'],
               'utilisation': v.get('utilization.gpu'), 'memoire_utilisee_mo': v.get('memory.used'),
               'memoire_totale_mo': v.get('memory.total'), 'temperature_c': v.get('temperature.gpu'),
               'puissance_w': v.get('power.draw'), 'puissance_max_w': v.get('power.limit'), 'frequence_mhz': v.get('clocks.gr'),
               'frequence_max_mhz': v.get('clocks.max.gr'), 'frequence_memoire_mhz': v.get('clocks.mem'),
               'ventilateur': v.get('fan.speed'), 'encodeur': v.get('utilization.encoder'), 'decodeur': v.get('utilization.decoder')}
        if gen and voies:
            res['lien'] = f'PCIe {gen:g}.0 ×{voies:g}'
        return res

    def _sysfs(self, c):
        """amdgpu, radeon et nouveau : ce que le pilote publie dans /sys."""
        d, l = c['dossier'], self.l
        res = {'utilisation': l.nombre(d, 'gpu_busy_percent'), 'memoire_utilisee_mo': l.nombre(d, 'mem_info_vram_used', diviseur=Mo),
               'memoire_totale_mo': l.nombre(d, 'mem_info_vram_total', diviseur=Mo),
               'memoire_partagee_mo': l.nombre(d, 'mem_info_gtt_used', diviseur=Mo),
               'memoire_partagee_totale_mo': l.nombre(d, 'mem_info_gtt_total', diviseur=Mo),
               'video': l.nombre(d, 'vcn_busy_percent')}
        frequences = analyser_frequences(l.texte_sys(f'{d}/pp_dpm_sclk'))
        res['frequence_mhz'], res['frequence_max_mhz'] = frequences
        res['frequence_memoire_mhz'] = analyser_frequences(l.texte_sys(f'{d}/pp_dpm_mclk'))[0]
        res.update({k: v for k, v in self._hwmon(d).items() if v is not None})
        return res

    def _hwmon(self, d):
        l = self.l
        for h in l.lister_sys(f'{d}/hwmon'):
            b = f'{d}/hwmon/{h}'
            puissance = l.nombre(b, 'power1_average', diviseur=1e6)
            res = {'temperature_c': l.nombre(b, 'temp1_input', diviseur=1000), 'temperature_critique_c': l.nombre(b, 'temp1_crit', diviseur=1000),
                   'puissance_w': puissance if puissance is not None else l.nombre(b, 'power1_input', diviseur=1e6),
                   'puissance_max_w': l.nombre(b, 'power1_cap', diviseur=1e6), 'frequence_mhz': l.nombre(b, 'freq1_input', diviseur=1e6)}
            tours, maxi = l.nombre(b, 'pwm1'), l.nombre(b, 'pwm1_max') or 255
            if tours is not None:
                res['ventilateur'] = 100 * tours / maxi
            return res
        return {}

    def _intel(self, c, instant):
        """i915 et xe ne publient pas de pourcentage : on le déduit du temps passé au repos (RC6) entre deux relevés."""
        l, d = self.l, c['dossier']
        if c['pilote'] == 'xe':
            g = f'{d}/tile0/gt0'
            repos = l.nombre(g, 'gtidle/idle_residency_ms')
            freq, maxi = l.nombre(g, 'freq0/act_freq'), l.nombre(g, 'freq0/max_freq')
        else:
            g = f'{d}/drm/{c["carte"]}'
            repos = l.nombre(g, 'gt/gt0/rc6_residency_ms')
            repos = l.nombre(g, 'power/rc6_residency_ms') if repos is None else repos
            freq, maxi = l.nombre(g, 'gt_act_freq_mhz'), l.nombre(g, 'gt_max_freq_mhz')
        res = {'frequence_mhz': freq, 'frequence_max_mhz': maxi, 'utilisation': None}
        avant = self.repos.get(c['adresse'])
        if repos is not None:
            self.repos[c['adresse']] = (instant, repos)
            if avant and instant > avant[0] and repos >= avant[1]:
                res['utilisation'] = round(max(0.0, min(100.0, 100 - (repos - avant[1]) / (instant - avant[0]) / 10)), 1)
        res.update({k: v for k, v in self._hwmon(d).items() if v is not None and k != 'frequence_mhz'})
        return res


def analyser_frequences(texte):
    """(fréquence active, la plus haute) en MHz d'après pp_dpm_sclk (« 1: 666Mhz * »), ou (None, None)."""
    active, toutes = None, []
    for ligne in (texte or '').splitlines():
        m = re.match(r'\s*\S+:\s*(\d+)\s*Mhz\s*(\*?)', ligne, re.I)
        if m:
            toutes.append(int(m[1]))
            if m[2]:
                active = int(m[1])
    return active, max(toutes, default=None)


GENERATIONS_PCIE = {'2.5': 1, '5': 2, '5.0': 2, '8.0': 3, '16.0': 4, '32.0': 5, '64.0': 6}


def lien_pcie(lecteur, dossier):
    """« PCIe 3.0 ×4 » du lien actuel d'un périphérique, ou None."""
    vitesse, voies = lecteur.valeur(dossier, 'current_link_speed'), lecteur.nombre(dossier, 'current_link_width')
    gen = GENERATIONS_PCIE.get((vitesse or '').split(' ')[0])
    return f'PCIe {gen}.0 ×{voies}' if gen and voies else None


def analyser_fdinfo(texte):
    """(client, carte, {moteur: ns}, octets de mémoire vidéo) d'un descripteur DRM, ou None. Le client sert à ne pas compter
    deux fois un même contexte ouvert sur plusieurs descripteurs."""
    v = {}
    for ligne in texte.splitlines():
        cle, _, reste = ligne.partition(':')
        if cle.startswith('drm-'):
            v[cle] = reste.split()
    if 'drm-client-id' not in v or not v.get('drm-pdev'):
        return None
    moteurs = {k[len('drm-engine-'):]: int(x[0]) for k, x in v.items()
               if k.startswith('drm-engine-') and not k.startswith('drm-engine-capacity') and x and x[0].isdigit()}

    def octets(cle):
        x = v.get(cle)
        if not x or not x[0].isdigit():
            return None
        return int(x[0]) * {'KiB': 1024, 'MiB': Mo, 'GiB': 1024 * Mo}.get(x[1] if len(x) > 1 else '', 1)
    memoire = next((o for o in (octets(k) for k in ('drm-resident-vram', 'drm-memory-vram', 'drm-resident-vram0',
                                                     'drm-resident-system0', 'drm-resident-system')) if o is not None), 0)
    return v['drm-client-id'][0], v['drm-pdev'][0].lower(), moteurs, memoire


# ======================================================================================================================
# Disques
# ======================================================================================================================
IGNORES = re.compile(r'^(loop|ram|zram|dm-|md|sr|fd|nbd)')


def type_disque(nom, rotatif, amovible):
    if nom.startswith('nvme'):
        return 'SSD NVMe'
    if nom.startswith('mmcblk'):
        return 'Carte mémoire'
    if nom.startswith('vd'):
        return 'Disque virtuel'
    if amovible:
        return 'Disque amovible'
    return 'Disque dur' if rotatif else 'SSD'


def analyser_stat_disque(texte):
    """(octets lus, octets écrits, ms d'activité) de /sys/block/X/stat."""
    v = [int(x) for x in texte.split()]
    return v[2] * SECTEUR, v[6] * SECTEUR, v[9]


def analyser_montages(texte):
    """[(périphérique, montage, type)] des vrais disques de /proc/mounts, chaque périphérique une seule fois (le premier
    montage), sans les images de Snap."""
    vus, res = set(), []
    for ligne in (texte or '').splitlines():
        c = ligne.split()
        if len(c) < 3 or not c[0].startswith('/dev/') or c[0].startswith('/dev/loop') or c[0] in vus:
            continue
        vus.add(c[0])
        res.append((c[0], re.sub(r'\\(\d{3})', lambda m: chr(int(m[1], 8)), c[1]), c[2]))
    return res


class Disques:
    def __init__(self, lecteur):
        self.l = lecteur
        self.avant = {}

    def mesurer(self, instant):
        l, res = self.l, []
        volumes = self._volumes()
        for nom in l.lister_sys('block'):
            if IGNORES.match(nom) or not l.nombre('block', nom, 'size'):
                continue
            b = f'block/{nom}'
            try:
                releve = analyser_stat_disque(l.texte_sys(f'{b}/stat') or '')
            except (IndexError, ValueError):
                continue
            avant = self.avant.get(nom)
            self.avant[nom] = (instant, *releve)
            amovible = l.valeur(b, 'removable') == '1'
            d = {'id': nom, 'nom': ' '.join(x for x in (l.valeur(b, 'device/vendor'), l.valeur(b, 'device/model')) if x and not
                                            x.startswith('0x')) or nom,
                 'type': type_disque(nom, l.valeur(b, 'queue/rotational') == '1', amovible), 'amovible': amovible,
                 'lecture_seule': l.valeur(b, 'ro') == '1', 'taille_octets': l.nombre(b, 'size') * SECTEUR,
                 'lu_octets': releve[0], 'ecrit_octets': releve[1], 'temperature_c': self._temperature(b),
                 'lien': lien_pcie(l, f'{b}/device/device'), 'volumes': [v for v in volumes if nom in v['disques']],
                 'lecture_o_s': None, 'ecriture_o_s': None, 'activite': None}
            if avant and instant > avant[0]:
                dt = instant - avant[0]
                d['lecture_o_s'] = max(0, releve[0] - avant[1]) / dt
                d['ecriture_o_s'] = max(0, releve[1] - avant[2]) / dt
                d['activite'] = round(max(0.0, min(100.0, (releve[2] - avant[3]) / dt / 10)), 1)
            res.append(d)
        self.avant = {d['id']: self.avant[d['id']] for d in res}
        return res

    def _temperature(self, b):
        for h in self.l.lister_sys(f'{b}/device'):
            if h.startswith('hwmon') and h != 'hwmon':
                return self.l.nombre(b, 'device', h, 'temp1_input', diviseur=1000)
        for h in self.l.lister_sys(f'{b}/device/hwmon'):
            return self.l.nombre(b, 'device/hwmon', h, 'temp1_input', diviseur=1000)
        return None

    def _volumes(self):
        res = []
        for periph, montage, fs in analyser_montages(self.l.texte_proc('mounts')):
            numero, espace = self.l.numero(periph), self.l.espace(montage)
            if numero is None or not espace or not espace[0]:
                continue
            res.append({'peripherique': periph, 'montage': montage, 'systeme': fs, 'disques': self.l.disque_de(numero),
                        'total_octets': espace[0], 'utilise_octets': espace[1], 'libre_octets': espace[2]})
        return res


# ======================================================================================================================
# Réseau
# ======================================================================================================================
def analyser_if_inet6(texte):
    """{interface: [adresses IPv6]}, les adresses de lien local en dernier."""
    res = {}
    for ligne in (texte or '').splitlines():
        c = ligne.split()
        if len(c) == 6:
            res.setdefault(c[5], []).append((c[3] == '20', str(ipaddress.IPv6Address(int(c[0], 16)))))
    return {k: [a for _, a in sorted(v)] for k, v in res.items()}


def analyser_wireless(texte):
    """{interface: signal en dBm} d'après /proc/net/wireless."""
    res = {}
    for ligne in (texte or '').splitlines():
        m = re.match(r'\s*(\S+):\s+\S+\s+[-\d.]+\s+(-?\d+)', ligne)
        if m:
            res[m[1]] = int(m[2])
    return res


class Reseau:
    def __init__(self, lecteur):
        self.l = lecteur
        self.avant = {}

    def _type(self, nom):
        """Type d'interface à montrer, ou None : ponts, conteneurs et boucle locale ne disent rien du poste."""
        c = f'class/net/{nom}'
        if self.l.existe(c, 'wireless') or self.l.existe(c, 'phy80211'):
            return 'Wi-Fi'
        if self.l.existe(c, 'tun_flags') and not nom.startswith(('vnet', 'tap')):
            return 'VPN'
        if 'DEVTYPE=wireguard' in (self.l.texte_sys(f'{c}/uevent') or ''):
            return 'VPN'
        if self.l.existe(c, 'device'):
            return 'Mobile' if nom.startswith('ww') else 'Partage USB' if nom.startswith(('usb', 'enx')) else 'Ethernet'
        return None

    def mesurer(self, instant):
        l, res = self.l, []
        ipv6, signaux = analyser_if_inet6(l.texte_proc('net/if_inet6')), analyser_wireless(l.texte_proc('net/wireless'))
        for nom in l.lister_sys('class/net'):
            type_ = self._type(nom)
            if type_ is None:
                continue
            c = f'class/net/{nom}'
            recu, envoye = l.nombre(c, 'statistics/rx_bytes') or 0, l.nombre(c, 'statistics/tx_bytes') or 0
            etat, vitesse = l.valeur(c, 'operstate'), l.nombre(c, 'speed')
            avant = self.avant.get(nom)
            self.avant[nom] = (instant, recu, envoye)
            r = {'id': nom, 'type': type_, 'connectee': etat == 'up' or (type_ == 'VPN' and l.valeur(c, 'carrier') == '1'),
                 'pilote': l.nom_lien(c, 'device/driver'), 'mac': l.valeur(c, 'address'), 'ipv4': l.adresse_ipv4(nom),
                 'ipv6': ipv6.get(nom, []), 'vitesse_mbit': vitesse if vitesse and vitesse > 0 and type_ != 'VPN' else None,
                 'signal_dbm': signaux.get(nom), 'recu_octets': recu, 'envoye_octets': envoye,
                 'reception_o_s': None, 'envoi_o_s': None}
            if avant and instant > avant[0]:
                dt = instant - avant[0]
                r['reception_o_s'], r['envoi_o_s'] = max(0, recu - avant[1]) / dt, max(0, envoye - avant[2]) / dt
            res.append(r)
        ordre = {'Ethernet': 0, 'Wi-Fi': 1, 'Mobile': 2, 'Partage USB': 3, 'VPN': 4}
        self.avant = {r['id']: self.avant[r['id']] for r in res}
        return sorted(res, key=lambda r: (not r['connectee'], ordre[r['type']], r['id']))


# ======================================================================================================================
# Batterie, mémoire, processeur
# ======================================================================================================================
ETATS_BATTERIE = {'Charging': 'En charge', 'Discharging': 'Sur batterie', 'Full': 'Pleine', 'Not charging': 'Branchée, sans charge'}


def lire_batteries(l):
    """Batteries du poste (pas celles d'une souris ou d'un casque : `scope` Device)."""
    res = []
    for nom in l.lister_sys('class/power_supply'):
        b = f'class/power_supply/{nom}'
        if l.valeur(b, 'type') != 'Battery' or l.valeur(b, 'scope') == 'Device':
            continue
        tension = l.nombre(b, 'voltage_now', diviseur=1e6)
        nominale = l.nombre(b, 'voltage_min_design', diviseur=1e6) or tension

        def energie(quoi):
            wh = l.nombre(b, f'energy_{quoi}', diviseur=1e6)
            ah = l.nombre(b, f'charge_{quoi}', diviseur=1e6)
            return wh if wh is not None else ah * nominale if ah is not None and nominale else None
        actuelle, pleine, neuve = energie('now'), energie('full'), energie('full_design')
        puissance, courant = l.nombre(b, 'power_now', diviseur=1e6), l.nombre(b, 'current_now', diviseur=1e6)
        if puissance is None and courant is not None and tension:
            puissance = courant * tension
        puissance = abs(puissance) if puissance is not None else None
        statut, limite = l.valeur(b, 'status'), l.nombre(b, 'charge_control_end_threshold')
        reste = None
        if puissance and puissance > 0.5 and actuelle is not None:
            if statut == 'Discharging':
                reste = actuelle / puissance * 3600
            elif statut == 'Charging' and pleine:
                reste = max(0.0, pleine * (limite or 100) / 100 - actuelle) / puissance * 3600
        res.append({'id': nom, 'nom': ' '.join(x for x in (l.valeur(b, 'manufacturer'), l.valeur(b, 'model_name')) if x) or nom,
                    'charge': l.nombre(b, 'capacity'), 'statut': statut, 'puissance_w': puissance, 'tension_v': tension,
                    'energie_wh': actuelle, 'energie_pleine_wh': pleine, 'energie_neuve_wh': neuve,
                    'sante': round(100 * pleine / neuve, 1) if pleine and neuve else None,
                    'cycles': l.nombre(b, 'cycle_count') or None, 'technologie': l.valeur(b, 'technology'),
                    'limite': limite if limite and limite < 100 else None, 'reste_s': reste})
    return res


def sur_secteur(l):
    """True, False, ou None si le poste n'a pas de prise mesurée."""
    prises = [l.valeur('class/power_supply', n, 'online') for n in l.lister_sys('class/power_supply')
              if l.valeur('class/power_supply', n, 'type') == 'Mains']
    return None if not prises else '1' in prises


def analyser_memoire(texte):
    """Répartition de la mémoire (Mo) d'après /proc/meminfo : programmes + cache + libre = total."""
    v = {m[1]: int(m[2]) / 1024 for m in re.finditer(r'^(\S+):\s+(\d+)', texte or '', re.M)}
    if 'MemTotal' not in v:
        return {}
    total, libre = v['MemTotal'], v.get('MemFree', 0)
    cache = v.get('Buffers', 0) + v.get('Cached', 0) + v.get('SReclaimable', 0) - v.get('Shmem', 0)
    return {'total_mo': total, 'libre_mo': libre, 'disponible_mo': v.get('MemAvailable', libre), 'cache_mo': max(0, cache),
            'programmes_mo': max(0, total - libre - max(0, cache)), 'partagee_mo': v.get('Shmem', 0), 'noyau_mo': v.get('Slab', 0),
            'a_ecrire_mo': v.get('Dirty', 0) + v.get('Writeback', 0), 'engagee_mo': v.get('Committed_AS', 0),
            'swap_total_mo': v.get('SwapTotal', 0), 'swap_utilise_mo': v.get('SwapTotal', 0) - v.get('SwapFree', 0)}


def analyser_barrettes(texte):
    """[{emplacement, taille_mo, type, vitesse_mts, forme, fabricant, reference}] d'après la fiche DMI d'udev, lisible sans
    être administrateur (contrairement à dmidecode). Les emplacements vides sont omis."""
    barrettes = {}
    for m in re.finditer(r'^E:MEMORY_DEVICE_(\d+)_(\w+)=(.*)$', texte or '', re.M):
        barrettes.setdefault(int(m[1]), {})[m[2]] = m[3].strip()
    res = []
    for _, b in sorted(barrettes.items()):
        taille = b.get('SIZE', '')
        if not taille.isdigit() or not int(taille):
            continue

        def connu(cle):
            x = b.get(cle)
            return x if x and x.lower() not in ('unknown', 'not specified', 'none') else None
        vitesse = connu('CONFIGURED_SPEED_MTS') or connu('SPEED_MTS')
        res.append({'emplacement': ' · '.join(x for x in (connu('BANK_LOCATOR'), connu('LOCATOR')) if x) or None,
                    'taille_mo': int(taille) / Mo, 'type': connu('TYPE'), 'vitesse_mts': int(vitesse) if (vitesse or '').isdigit() else None,
                    'forme': connu('FORM_FACTOR'), 'fabricant': connu('MANUFACTURER'), 'reference': connu('PART_NUMBER')})
    return res


def lire_zram(l):
    """{donnees_mo, occupe_mo, taux} de tous les swaps compressés en RAM, ou None."""
    donnees, occupe = 0, 0
    for nom in l.lister_sys('block'):
        if nom.startswith('zram'):
            v = (l.valeur('block', nom, 'mm_stat') or '').split()
            if len(v) > 2:
                donnees, occupe = donnees + int(v[0]), occupe + int(v[2])
    return {'donnees_mo': donnees / Mo, 'occupe_mo': occupe / Mo, 'taux': round(donnees / occupe, 1)} if occupe and donnees else None


def lire_processeur_fixe(l):
    """Ce qui ne change pas : cœurs physiques et logiques, sockets, architecture, virtualisation, caches."""
    paires, sockets, logiques = set(), set(), 0
    for nom in l.lister_sys('devices/system/cpu'):
        if re.fullmatch(r'cpu\d+', nom):
            t = f'devices/system/cpu/{nom}/topology'
            coeur, socle = l.valeur(t, 'core_id'), l.valeur(t, 'physical_package_id')
            logiques += 1
            if coeur is not None:
                paires.add((socle, coeur))
                sockets.add(socle)
    infos = l.texte_proc('cpuinfo') or ''
    drapeaux = re.search(r'^flags\s*:\s*(.*)$', infos, re.M)
    drapeaux = set(drapeaux[1].split()) if drapeaux else set()
    caches = {}
    for i in l.lister_sys('devices/system/cpu/cpu0/cache'):
        c = f'devices/system/cpu/cpu0/cache/{i}'
        if l.valeur(c, 'type') != 'Instruction' and l.valeur(c, 'level'):
            caches[l.valeur(c, 'level')] = l.valeur(c, 'size')
    maxi = l.nombre('devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq', diviseur=1000)
    return {'modele': pr.analyser_modele(infos), 'coeurs_physiques': len(paires) or None, 'coeurs_logiques': logiques or None,
            'sockets': len(sockets) or None, 'architecture': os.uname().machine, 'frequence_max_mhz': maxi,
            'virtualisation': 'AMD-V' if 'svm' in drapeaux else 'Intel VT-x' if 'vmx' in drapeaux else None,
            'machine_virtuelle': 'hypervisor' in drapeaux, 'cache_l2': caches.get('2'), 'cache_l3': caches.get('3'),
            'gouverneur': l.valeur('devices/system/cpu/cpu0/cpufreq/scaling_governor')}


def lire_ventilateurs(l):
    """[(nom, tours par minute)] des ventilateurs connus du noyau."""
    res = []
    for h in l.lister_sys('class/hwmon'):
        for f in l.lister_sys(f'class/hwmon/{h}'):
            m = re.fullmatch(r'fan(\d+)_input', f)
            if m:
                tours = l.nombre('class/hwmon', h, f)
                if tours is not None:
                    res.append(((l.valeur('class/hwmon', h, f'fan{m[1]}_label') or f'Ventilateur {m[1]}').replace('_', ' '), tours))
    return res


# ======================================================================================================================
# Programmes
# ======================================================================================================================
class Programmes:
    """Tous les programmes : mémoire, processeur, disque et carte graphique. Le disque et la carte graphique ne se lisent que
    pour ses propres programmes (ou pour tous, en administrateur)."""

    def __init__(self, lecteur, hz=None, page=None, coeurs=None, nom_utilisateur=None):
        self.l = lecteur
        self.hz = hz or os.sysconf('SC_CLK_TCK')
        self.page = page or os.sysconf('SC_PAGE_SIZE')
        self.coeurs = coeurs or os.cpu_count() or 1
        self.nom_utilisateur = nom_utilisateur or pr._nom_utilisateur
        self.noms = {}
        self.avant = {}

    def mesurer(self, instant, nvidia=None):
        """[{pid, nom, commande, uid, utilisateur, memoire_mo, cpu, lecture_o_s, ecriture_o_s, gpu, gpu_mo}] ; cpu et gpu en %
        de la machine et de la carte. nvidia : résultat d'analyser_pmon."""
        res, releves = [], {}
        for pid, texte in self.l.programmes():
            try:
                p = pr.analyser_stat_processus(texte)
                pages = int(texte[texte.rindex(')') + 2:].split()[21])
            except (ValueError, IndexError):
                continue
            if p['ppid'] == 2 or pid == 2:          # fils du noyau
                continue
            avant = self.avant.get(pid)
            avant = avant if avant and avant['debut'] == p['debut'] else None
            uid = self.l.uid(pid)
            if uid is None:
                continue
            io = {m[1]: int(m[2]) for m in re.finditer(r'^(read_bytes|write_bytes): (\d+)', self.l.texte_proc(f'{pid}/io') or '', re.M)}
            clients = {}
            for t in self.l.fdinfo(pid):
                f = analyser_fdinfo(t)
                if f:
                    clients[f[1], f[0]] = (f[2], f[3])
            moteurs = {}
            for (carte, _), (ns, _octets) in clients.items():
                for m, v in ns.items():
                    moteurs[carte, m] = moteurs.get((carte, m), 0) + v
            r = {'instant': instant, 'debut': p['debut'], 'ticks': p['ticks'], 'io': io, 'moteurs': moteurs,
                 'commande': avant['commande'] if avant else (self.l.texte_proc(f'{pid}/cmdline') or '').replace('\0', ' ').strip()}
            releves[pid] = r
            if uid not in self.noms:
                self.noms[uid] = self.nom_utilisateur(uid)
            o = {'pid': pid, 'debut': p['debut'], 'nom': nom_complet(p['nom'], r['commande']), 'commande': r['commande'], 'uid': uid,
                 'utilisateur': self.noms[uid], 'memoire_mo': pages * self.page / Mo, 'cpu': 0.0, 'lecture_o_s': None, 'ecriture_o_s': None,
                 'gpu': None, 'gpu_mo': sum(o for _, o in clients.values()) / Mo if clients else None}
            dt = instant - avant['instant'] if avant else 0
            if dt > 0:
                o['cpu'] = max(0.0, 100 * (p['ticks'] - avant['ticks']) / self.hz / dt / self.coeurs)
                if io and avant['io']:
                    o['lecture_o_s'] = max(0, io['read_bytes'] - avant['io']['read_bytes']) / dt
                    o['ecriture_o_s'] = max(0, io['write_bytes'] - avant['io']['write_bytes']) / dt
                if moteurs:
                    parts = [max(0, ns - avant['moteurs'].get(k, ns)) / dt / 1e7 for k, ns in moteurs.items()]
                    o['gpu'] = min(100.0, max(parts))      # moteurs en parallèle : le plus occupé, comme les outils du noyau
            if nvidia and pid in nvidia:
                o['gpu'] = max(o['gpu'] or 0.0, nvidia[pid][0])
                o['gpu_mo'] = (o['gpu_mo'] or 0.0) + nvidia[pid][1]
            res.append(o)
        self.avant = releves
        return res


def nom_complet(nom, commande):
    """Le noyau coupe le nom à 15 lettres : on le complète avec la ligne de commande quand elle commence pareil."""
    if len(nom) < 15 or not commande:
        return nom
    premier = os.path.basename(commande.split(' ')[0])
    return premier if premier.startswith(nom) else nom


# ======================================================================================================================
# Ensemble
# ======================================================================================================================
class Echantillonneur:
    def __init__(self, lecteur=None, horloge=time.monotonic):
        self.l = lecteur or Lecteur()
        self.horloge = horloge
        self.cartes, self.disques, self.reseau = Cartes(self.l), Disques(self.l), Reseau(self.l)
        self.barrettes = self.processeur = None

    def mesurer(self, nvidia=None):
        """L'objet complet ; nvidia : cartes lues par une SondeNvidia. Les débits valent None au premier relevé."""
        t = self.horloge()
        if self.barrettes is None:
            self.barrettes = analyser_barrettes(self.l.texte_udev('+dmi:id'))
            self.processeur = lire_processeur_fixe(self.l)
        memoire = analyser_memoire(self.l.texte_proc('meminfo'))
        memoire.update(barrettes=self.barrettes, zram=lire_zram(self.l))
        uptime = (self.l.texte_proc('uptime') or '').split()
        return {'gpus': self.cartes.mesurer(t, nvidia), 'disques': self.disques.mesurer(t), 'reseau': self.reseau.mesurer(t),
                'batteries': lire_batteries(self.l), 'secteur': sur_secteur(self.l), 'memoire': memoire,
                'processeur': self.processeur, 'ventilateurs': [{'nom': n, 'tours_min': v} for n, v in lire_ventilateurs(self.l)],
                'allume_depuis_s': float(uptime[0]) if uptime else None}


def mesure_directe(lecteur=None, duree=DUREE_DIRECTE_S, dormir=time.sleep, sonde=None):
    e = Echantillonneur(lecteur)
    sonde = sonde or SondeNvidia()
    e.mesurer()
    dormir(duree)
    sonde.lire(time.monotonic(), e.cartes.nvidia_eveillee())
    return e.mesurer(sonde.cartes)


def carte_principale(gpus):
    """La carte à montrer quand il n'y a de place que pour une : la plus occupée ; à égalité, la première qui se mesure."""
    mesurees = [g for g in gpus or [] if g.get('utilisation') is not None]
    return max(mesurees, key=lambda g: g['utilisation']) if mesurees else (gpus or [None])[0]


# --- textes -----------------------------------------------------------------------------------------------------------
def octets(n, base=1024, suffixe=''):
    """1536 -> « 1,5 Ko » ; None -> « — »."""
    if n is None:
        return '—'
    n = float(n)
    for unite in ('o', 'Ko', 'Mo', 'Go', 'To', 'Po'):
        if n < base or unite == 'Po':
            return f'{pr.fr(n, 0 if unite == "o" or n >= 100 else 1)} {unite}{suffixe}'
        n /= base


def debit(n):
    """Débit lisible : « 12,4 Mo/s »."""
    return octets(n, suffixe='/s')


def capacite(n):
    """Taille d'un disque en unités décimales, comme sur sa boîte : « 1,0 To »."""
    return octets(n, 1000)


def _pct(v):
    return '—' if v is None else f'{pr.fr(v, 0)} %'


def ligne_gpu(g):
    """« NVIDIA GeForce RTX 2060 : 12 % · 1,2 Go sur 6,0 Go · 54 °C · 32 W »."""
    if g.get('endormie'):
        return f'{g["nom"]} : en veille'
    if g.get('utilisation') is None and g.get('memoire_totale_mo') is None and g.get('frequence_mhz') is None:
        return f'{g["nom"]} : pas de mesure avec le pilote {g.get("pilote") or "absent"}'
    m = [_pct(g.get('utilisation'))]
    if g.get('memoire_totale_mo'):
        m.append(f'{octets(g["memoire_utilisee_mo"] * Mo)} sur {octets(g["memoire_totale_mo"] * Mo)}')
    if g.get('temperature_c') is not None:
        m.append(f'{pr.fr(g["temperature_c"], 0)} °C')
    if g.get('puissance_w') is not None:
        m.append(f'{pr.fr(g["puissance_w"], 0 if g["puissance_w"] >= 10 else 1)} W')
    if g.get('frequence_mhz') is not None:
        m.append(f'{pr.fr(g["frequence_mhz"], 0)} MHz')
    return f'{g["nom"]} : ' + ' · '.join(m)


def texte_gpus(gpus):
    return '\n'.join(ligne_gpu(g) for g in gpus) if gpus else 'Aucune carte graphique mesurable.'


def texte_materiel(m):
    """Sortie de `gagarine materiel`."""
    blocs = [('Cartes graphiques', [ligne_gpu(g) for g in m['gpus']])]
    disques = []
    for d in m['disques']:
        t = f' · {pr.fr(d["temperature_c"], 0)} °C' if d['temperature_c'] is not None else ''
        disques.append(f'{d["nom"]} ({d["type"]}, {capacite(d["taille_octets"])}) : lecture {debit(d["lecture_o_s"])} · '
                       f'écriture {debit(d["ecriture_o_s"])} · activité {_pct(d["activite"])}{t}')
        disques += [f'  {v["montage"]} : {octets(v["utilise_octets"])} sur {octets(v["total_octets"])} '
                    f'({_pct(100 * v["utilise_octets"] / v["total_octets"])})' for v in d['volumes']]
    blocs.append(('Disques', disques))
    blocs.append(('Réseau', [f'{r["id"]} ({r["type"]}) : ' + (f'réception {debit(r["reception_o_s"])} · envoi {debit(r["envoi_o_s"])}' +
                             (f' · {r["ipv4"]}' if r['ipv4'] else '') if r['connectee'] else 'non connectée') for r in m['reseau']]))
    batteries = []
    for b in m['batteries']:
        x = [_pct(b['charge']), ETATS_BATTERIE.get(b['statut'], 'état inconnu')]
        if b['puissance_w']:
            x.append(f'{pr.fr(b["puissance_w"])} W')
        if b['sante']:
            x.append(f'santé {_pct(b["sante"])}')
        batteries.append(f'{b["nom"]} : ' + ' · '.join(x))
    blocs.append(('Batterie', batteries))
    r = m['memoire']
    memoire = []
    if r.get('total_mo'):
        memoire.append(f'programmes {octets(r["programmes_mo"] * Mo)} · cache {octets(r["cache_mo"] * Mo)} · '
                       f'libre {octets(r["libre_mo"] * Mo)} · total {octets(r["total_mo"] * Mo)}')
    for b in r.get('barrettes') or []:
        memoire.append('  ' + ' · '.join(x for x in (octets(b['taille_mo'] * Mo), b['type'], f'{b["vitesse_mts"]} MT/s' if b['vitesse_mts']
                                                      else None, b['fabricant']) if x))
    blocs.append(('Mémoire', memoire))
    return '\n\n'.join(titre + '\n' + '\n'.join('  ' + x for x in lignes) for titre, lignes in blocs if lignes)


def _commande(nom, choisir, texte):
    def commande(args, ctx):
        if args not in ([], ['--json']):
            print(f'usage : gagarine {nom} [--json]', file=sys.stderr)
            return 2
        m = choisir(mesure_directe())
        print(json.dumps(m, ensure_ascii=False) if args else texte(m))
        return 0
    return commande


COMMANDES = {'materiel': _commande('materiel', lambda m: m, texte_materiel),
             'gpu': _commande('gpu', lambda m: m['gpus'], texte_gpus)}
