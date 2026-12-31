"""Textes et séries des pages « Matériel » (1.6.0), sans GTK : tout ce qui se teste sans affichage."""
import math

from gagarine import materiel as mat
from gagarine import processeur as pr

Mo = mat.Mo
DEBIT_MIN = 10 * 1024        # une courbe de débit ne grossit pas des miettes : 10 Ko/s au moins en haut de l'axe


def fr(v, decimales=0, unite=''):
    """« 12,5 W » ; None -> None (la fiche masque alors la ligne)."""
    return None if v is None else pr.fr(v, decimales) + unite


def separer(texte):
    """« 12,4 Mo/s » -> (« 12,4 », « Mo/s ») : grand nombre et petite unité d'une lecture."""
    nombre, _, unite = texte.partition(' ')
    return nombre, (' ' + unite if unite else '')


def pourcent(v):
    return '—' if v is None else f'{pr.fr(v, 0)} %'


def taille_mo(v):
    return None if v is None else mat.octets(v * Mo)


def duree(s):
    """« 3 h 05 », « 12 min », « 4 j 2 h »."""
    if s is None:
        return None
    minutes = int(s // 60)
    if minutes < 60:
        return f'{minutes} min'
    if minutes < 48 * 60:
        return f'{minutes // 60} h {minutes % 60:02d}'
    return f'{minutes // 1440} j {minutes % 1440 // 60} h'


def haut_echelle(maxi, mini=DEBIT_MIN):
    """Haut d'un axe de débit : la première valeur ronde (1, 2, 5, 10… Ko, Mo) au-dessus du maximum."""
    v = max(maxi, mini)
    unite = 1024 ** int(math.log(v, 1024))
    for pas in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1024):
        if v <= pas * unite:
            return pas * unite
    return v


def haut_rond(maxi, mini=10):
    """Haut d'un axe ordinaire (watts) : 10, 20, 50, 100…"""
    v = max(maxi, mini)
    p = 10 ** math.floor(math.log10(v))
    return next((k * p for k in (1, 2, 5, 10) if v <= k * p), v)


def partie(utilise, total):
    return 100 * utilise / total if utilise is not None and total else None


def niveau_volume(pct):
    return 'alerte' if pct >= 95 else 'vigilance' if pct >= 85 else ''


def releves(m):
    """{clé de courbe: valeur} d'une mesure ; les valeurs absentes sont omises."""
    r = {}
    for g in m['gpus']:
        c = f'gpu:{g["id"]}:'
        dort = g.get('endormie')
        r[c + 'utilisation'] = 0 if dort else g.get('utilisation')
        r[c + 'memoire'] = partie(g.get('memoire_utilisee_mo'), g.get('memoire_totale_mo'))
        r[c + 'temperature'], r[c + 'puissance'] = g.get('temperature_c'), g.get('puissance_w')
    for d in m['disques']:
        for k in ('lecture_o_s', 'ecriture_o_s', 'activite'):
            r[f'disque:{d["id"]}:{k}'] = d[k]
        r[f'disque:{d["id"]}:total'] = None if d['lecture_o_s'] is None else d['lecture_o_s'] + d['ecriture_o_s']
    for i in m['reseau']:
        for k in ('reception_o_s', 'envoi_o_s'):
            r[f'reseau:{i["id"]}:{k}'] = i[k]
        r[f'reseau:{i["id"]}:total'] = None if i['reception_o_s'] is None else i['reception_o_s'] + i['envoi_o_s']
    for b in m['batteries']:
        r[f'batterie:{b["id"]}:charge'], r[f'batterie:{b["id"]}:puissance'] = b['charge'], b['puissance_w']
    r['swap'] = partie(m['memoire'].get('swap_utilise_mo'), m['memoire'].get('swap_total_mo'))
    return {k: v for k, v in r.items() if v is not None}


# --- fiches : [(étiquette, valeur ou None)] ---------------------------------------------------------------------------
def nature_gpu(g):
    """Phrase sous le nom de la carte."""
    if g.get('endormie'):
        return 'En veille pour économiser l’énergie. Gagarine ne la réveille pas : les mesures reprendront dès qu’un programme s’en servira.'
    if g.get('utilisation') is None and g.get('memoire_totale_mo') is None:
        if g.get('pilote') == 'nvidia':
            return 'Lecture de la carte…'
        return f'Le pilote {g.get("pilote") or "(aucun)"} ne publie pas l’utilisation de cette carte.'
    return None


def fiche_gpu(g):
    f, fm = g.get('frequence_mhz'), g.get('frequence_max_mhz')
    p, pm = g.get('puissance_w'), g.get('puissance_max_w')
    partagee = g.get('memoire_partagee_mo')
    return [('Fréquence', None if f is None else f'{pr.fr(f, 0)} MHz' + (f' sur {pr.fr(fm, 0)}' if fm else '')),
            ('Fréquence mémoire', fr(g.get('frequence_memoire_mhz'), 0, ' MHz')),
            ('Limite de puissance', fr(pm, 0, ' W') if p is not None else None),
            ('Mémoire partagée', None if partagee is None else
             f'{taille_mo(partagee)} sur {taille_mo(g.get("memoire_partagee_totale_mo")) or "—"}'),
            ('Encodage vidéo', fr(g.get('encodeur'), 0, ' %')), ('Décodage vidéo', fr(g.get('decodeur'), 0, ' %')),
            ('Moteur vidéo', fr(g.get('video'), 0, ' %')), ('Ventilateur', fr(g.get('ventilateur'), 0, ' %')),
            ('Liaison', g.get('lien')), ('Pilote', ' '.join(x for x in (g.get('pilote'), g.get('version_pilote')) if x) or None),
            ('Emplacement PCI', g.get('adresse'))]


def fiche_processeur(fixe, proc, ventilateurs, allume):
    fixe, proc = fixe or {}, proc or {}
    phys, logi = fixe.get('coeurs_physiques'), fixe.get('coeurs_logiques')
    charge = proc.get('charge')
    if isinstance(charge, (list, tuple)):
        charge = ' · '.join(pr.fr(x, 2) for x in charge)
    elif isinstance(charge, (int, float)):
        charge = pr.fr(charge, 2)
    lignes = [('Cœurs', None if not logi else f'{phys} physiques, {logi} logiques' if phys else str(logi)),
              ('Fréquence maximale', None if not fixe.get('frequence_max_mhz') else pr.fr(fixe['frequence_max_mhz'] / 1000, 2) + ' GHz'),
              ('Charge moyenne', charge or None), ('Sockets', str(fixe['sockets']) if (fixe.get('sockets') or 1) > 1 else None),
              ('Cache L2', cache(fixe.get('cache_l2'))), ('Cache L3', cache(fixe.get('cache_l3'))),
              ('Architecture', fixe.get('architecture')), ('Gestion d’énergie', fixe.get('gouverneur')),
              ('Virtualisation', 'Machine virtuelle' if fixe.get('machine_virtuelle') else fixe.get('virtualisation'))]
    lignes += [(nom_ventilateur(v['nom']), f'{pr.fr(v["tours_min"], 0)} tr/min' if v['tours_min'] else 'Arrêté') for v in ventilateurs or []]
    return lignes + [('Allumé depuis', duree(allume))]


def nom_ventilateur(nom):
    """« cpu fan » -> « Ventilateur processeur » ; un nom inconnu est gardé."""
    court = nom.lower().replace('fan', '').strip(' _-')
    return 'Ventilateur ' + {'cpu': 'processeur', 'gpu': 'carte graphique', 'mid': 'central'}.get(court, court) if court else 'Ventilateur'


def cache(texte):
    """« 8192K » -> « 8,0 Mo »."""
    if not texte or not texte[:-1].isdigit():
        return None
    return mat.octets(int(texte[:-1]) * {'K': 1024, 'M': Mo}.get(texte[-1], 1))


def fiche_memoire(m):
    z = m.get('zram')
    return [('Total', taille_mo(m.get('total_mo'))), ('Disponible', taille_mo(m.get('disponible_mo'))),
            ('Partagée', taille_mo(m.get('partagee_mo'))), ('Noyau', taille_mo(m.get('noyau_mo'))),
            ('À écrire sur disque', taille_mo(m.get('a_ecrire_mo'))), ('Promise aux programmes', taille_mo(m.get('engagee_mo'))),
            ('Swap compressé (zram)', None if not z else
             f'{taille_mo(z["donnees_mo"])} dans {taille_mo(z["occupe_mo"])} (÷ {pr.fr(z["taux"])})')]


def titre_barrette(b):
    """(titre, sous-titre) d'une barrette de mémoire."""
    titre = ' '.join(x for x in (taille_mo(b['taille_mo']).replace(',0 ', ' '), b['type'] if b['type'] != 'RAM' else None) if x)
    sous = [f'{b["vitesse_mts"]} MT/s' if b['vitesse_mts'] else None, b['forme'], b['fabricant'], b['reference'], b['emplacement']]
    return titre, ' · '.join(x for x in sous if x)


def fiche_disque(d):
    return [('Capacité', mat.capacite(d['taille_octets'])), ('Type', d['type']), ('Température', fr(d['temperature_c'], 0, ' °C')),
            ('Lu depuis l’allumage', mat.octets(d['lu_octets'])), ('Écrit depuis l’allumage', mat.octets(d['ecrit_octets'])),
            ('Liaison', d['lien']), ('Périphérique', '/dev/' + d['id']), ('Accès', 'Lecture seule' if d['lecture_seule'] else None)]


def fiche_reseau(r):
    signal = r['signal_dbm']
    qualite = None if signal is None else 'excellent' if signal >= -55 else 'bon' if signal >= -67 else 'moyen' if signal >= -75 else 'faible'
    v = r['vitesse_mbit']
    return [('Adresse IPv4', r['ipv4']), ('Adresse IPv6', r['ipv6'][0] if r['ipv6'] else None),
            ('Signal', None if signal is None else f'{str(signal).replace("-", "−")} dBm ({qualite})'),
            ('Vitesse du lien', None if not v else f'{pr.fr(v / 1000, 1 if v % 1000 else 0)} Gbit/s' if v >= 1000 else f'{v} Mbit/s'),
            ('Reçu depuis l’allumage', mat.octets(r['recu_octets'])), ('Envoyé depuis l’allumage', mat.octets(r['envoye_octets'])),
            ('Adresse MAC', r['mac']), ('Pilote', r['pilote'])]


def phrase_batterie(b):
    """« Sur batterie, encore 1 h 32 environ. »"""
    etat = mat.ETATS_BATTERIE.get(b['statut'], 'État inconnu')
    reste = duree(b['reste_s'])
    if reste and b['statut'] == 'Discharging':
        return f'{etat}, encore {reste} environ à ce rythme.'
    if reste and b['statut'] == 'Charging':
        return f'{etat}, prête dans {reste} environ.'
    return etat + '.'


def fiche_batterie(b):
    def wh(v):
        return fr(v, 1, ' Wh')
    return [('Énergie restante', wh(b['energie_wh'])), ('Santé', fr(b['sante'], 0, ' %')), ('Pleine aujourd’hui', wh(b['energie_pleine_wh'])),
            ('Pleine à neuf', wh(b['energie_neuve_wh'])), ('Limite de charge', fr(b['limite'], 0, ' %')),
            ('Cycles', None if not b['cycles'] else str(b['cycles'])), ('Tension', fr(b['tension_v'], 1, ' V')),
            ('Technologie', b['technologie'])]


# --- barre latérale, tuiles, programmes -------------------------------------------------------------------------------
def compteurs(m, cpu=None):
    """{page: texte} des compteurs vivants des pages Matériel."""
    g = mat.carte_principale(m['gpus']) if m else None
    b = m['batteries'][0] if m and m['batteries'] else None
    return {'processeur': None if cpu is None else pourcent(cpu),
            'gpu': None if not g else 'veille' if g.get('endormie') else None if g.get('utilisation') is None else pourcent(g['utilisation']),
            'batterie': None if not b or b['charge'] is None else pourcent(b['charge'])}


def tuiles(m):
    """[(clé, page, icône, titre, lecture, détail, courbe, jeton, max)] des tuiles « Matériel » de l'Aperçu."""
    t = []
    for g in m['gpus']:
        if g.get('endormie'):
            lecture, detail = 'En veille', ''
        else:
            lecture = pourcent(g.get('utilisation'))
            temp = fr(g.get('temperature_c'), 0, ' °C')
            detail = ' · '.join(x for x in (f'{taille_mo(g["memoire_utilisee_mo"])} vidéo' if g.get('memoire_utilisee_mo') is not None
                                            else None, temp) if x)
        t.append((f'gpu:{g["id"]}', 'gpu', 'video-display-symbolic', g['nom'], lecture, detail, f'gpu:{g["id"]}:utilisation', 'gagarine_gpu', 100))
    for d in m['disques']:
        volumes = [v for v in d['volumes'] if v['total_octets'] > 4 * 1024 ** 3]
        libre = sum(v['libre_octets'] for v in volumes)
        total = None if d['lecture_o_s'] is None else d['lecture_o_s'] + d['ecriture_o_s']
        t.append((f'disque:{d["id"]}', 'disques', 'drive-harddisk-symbolic', d['nom'], mat.debit(total),
                  f'{mat.octets(libre)} libres' if volumes else d['type'], f'disque:{d["id"]}:total', 'gagarine_disque', None))
    for r in m['reseau']:
        if r['connectee']:
            t.append((f'reseau:{r["id"]}', 'reseau', icone_reseau(r), f'{r["type"]} ({r["id"]})', mat.debit(r['reception_o_s']),
                      f'envoi {mat.debit(r["envoi_o_s"])}', f'reseau:{r["id"]}:total', 'gagarine_reseau', None))
    for b in m['batteries']:
        t.append((f'batterie:{b["id"]}', 'batterie', 'battery-symbolic', 'Batterie', pourcent(b['charge']),
                  mat.ETATS_BATTERIE.get(b['statut'], ''), f'batterie:{b["id"]}:charge', 'gagarine_batterie', 100))
    return t


def icone_reseau(r):
    return {'Wi-Fi': 'network-wireless-symbolic', 'VPN': 'network-vpn-symbolic', 'Mobile': 'network-cellular-symbolic'}.get(
        r['type'], 'network-wired-symbolic')


def programmes_gpu(programmes, n=6):
    """Les programmes qui se servent d'une carte graphique, les plus actifs d'abord, puis les plus gros en mémoire vidéo."""
    p = [x for x in programmes or [] if (x['gpu'] or 0) >= 0.05 or (x['gpu_mo'] or 0) >= 1]
    return sorted(p, key=lambda x: (-round(x['gpu'] or 0, 1), -(x['gpu_mo'] or 0)))[:n]


def correspond(programme, recherche):
    """Tous les mots de la recherche sont-ils dans le nom, la commande, l'utilisateur ou le PID ?"""
    foin = f'{programme["nom"]} {programme["commande"]} {programme["utilisateur"]} {programme["pid"]}'.lower()
    return all(mot in foin for mot in recherche.lower().split())
