"""Logique de l'indicateur, sans GTK : niveaux, libellés, contenu du menu, surcharge d'autostart.

Ce module n'importe que la bibliothèque standard et `gagarine.materiel` (cartes graphiques) : il se teste sans affichage.
"""
import json
import os
import re
import shlex

from gagarine import materiel

IDENTIFIANT_AUTOSTART = 'io.github.mawena.Gagarine.Indicateur.desktop'
VIGILANCE_DEFAUT = 85
SEUIL_DEFAUT = 95

NORMAL, VIGILANCE, ALERTE = 'normal', 'vigilance', 'alerte'
ICONES = {
    NORMAL: 'gagarine-indicateur-normal-symbolic',
    VIGILANCE: 'gagarine-indicateur-vigilance-symbolic',
    ALERTE: 'gagarine-indicateur-alerte-symbolic',
}


# --- Lecture des données -----------------------------------------------------------------------------------------------

def ram_depuis_meminfo(texte):
    """Pourcentage de RAM utilisée : 100 − MemAvailable / MemTotal. None si le texte est inutilisable."""
    m = dict(re.findall(r'^(MemTotal|MemAvailable):\s+(\d+)', texte or '', re.M))
    try:
        return 100 * (1 - int(m['MemAvailable']) / int(m['MemTotal']))
    except (KeyError, ValueError, ZeroDivisionError):
        return None


def lire_cpu_stat(texte):
    """Relevé (occupé, total) en ticks de la ligne « cpu » de /proc/stat, ou None si le texte est inutilisable.

    total = user + nice + system + idle + iowait + irq + softirq + steal (guest et guest_nice sont déjà dans user et nice) ;
    occupé = total − idle − iowait."""
    m = re.search(r'^cpu\s+(.*)$', texte or '', re.M)
    if not m:
        return None
    try:
        v = [int(x) for x in m.group(1).split()]
    except ValueError:
        return None
    v = (v + [0] * 8)[:8]
    somme = sum(v)
    return (somme - v[3] - v[4], somme)


def cpu_glissant(releves):
    """% du processeur occupé entre le plus ancien et le plus récent des relevés (occupé, total) : une moyenne glissante.
    None s'il y a moins de deux relevés ou si aucun tick ne s'est écoulé."""
    if len(releves) < 2:
        return None
    (occupe0, total0), (occupe1, total1) = releves[0], releves[-1]
    if total1 <= total0:
        return None
    return max(0.0, min(100.0, 100.0 * (occupe1 - occupe0) / (total1 - total0)))


def lire_json(octets):
    """Objet JSON (dictionnaire) lu dans la sortie d'une commande ; None si vide, invalide ou pas un objet."""
    try:
        if isinstance(octets, (bytes, bytearray)):
            octets = octets.decode('utf-8', 'replace')
        donnees = json.loads(octets)
    except (ValueError, TypeError):
        return None
    return donnees if isinstance(donnees, dict) else None


def commande_gagarine(env=None):
    """Commande `gagarine` sous forme de liste : variable GAGARINE_COMMANDE (peut contenir des arguments), sinon `gagarine`."""
    env = os.environ if env is None else env
    try:
        liste = shlex.split(env.get('GAGARINE_COMMANDE') or '')
    except ValueError:
        liste = []
    return liste or ['gagarine']


def _nombre(valeur, defaut):
    try:
        return float(valeur)
    except (TypeError, ValueError):
        return defaut


def seuils(etat):
    """(vigilance, seuil) tirés des réglages de `etat --json`, avec des valeurs par défaut."""
    reglages = (etat or {}).get('reglages') if isinstance((etat or {}).get('reglages'), dict) else {}
    return (_nombre(reglages.get('vigilance'), VIGILANCE_DEFAUT), _nombre(reglages.get('seuil'), SEUIL_DEFAUT))


def figes(etat):
    """Liste des programmes figés (dictionnaires valides) de `etat --json`."""
    liste = (etat or {}).get('figes')
    if not isinstance(liste, list):
        return []
    return [p for p in liste if isinstance(p, dict) and isinstance(p.get('pid'), int)]


def travaux_en_file(file_etat):
    """Nombre de travaux en file d'après `file --etat --json` (None si inconnu)."""
    travaux = (file_etat or {}).get('travaux')
    return len(travaux) if isinstance(travaux, list) else None


def fuites(etat):
    """Fuites de mémoire en cours (`fuites` de `etat --json`, 1.3.0), les plus rapides d'abord ; vide si le cœur n'en parle pas."""
    liste = (etat or {}).get('fuites')
    if not isinstance(liste, list):
        return []
    valides = [f for f in liste if isinstance(f, dict) and isinstance(f.get('pid'), int)]
    return sorted(valides, key=lambda f: -_nombre(f.get('pente_mo_min'), 0))


def en_cours_file(file_etat):
    """Nombre de travaux « en cours » d'après `file --etat --json` : champ `en_cours` (1.3.0), sinon compté ; None si inconnu."""
    d = file_etat or {}
    n = d.get('en_cours')
    if isinstance(n, int) and not isinstance(n, bool) and n >= 0:
        return n
    travaux = d.get('travaux')
    if isinstance(travaux, list):
        return sum(1 for t in travaux if isinstance(t, dict) and t.get('etat') == 'en cours') or None
    return None


def candidats_menage(menage):
    """Candidats valides de `menage --json` (id texte non vide et sans espace, ne commençant pas par un tiret),
    les plus gros d'abord. Liste vide si la commande est absente ou la réponse inutilisable."""
    liste = (menage or {}).get('candidats')
    if not isinstance(liste, list):
        return []
    valides = []
    for c in liste:
        identifiant = str(c.get('id') if isinstance(c, dict) and c.get('id') is not None else '')
        if identifiant and not identifiant.startswith('-') and not any(x.isspace() for x in identifiant):
            valides.append(c)
    return sorted(valides, key=lambda c: -_nombre(c.get('memoire_mo'), 0))


def action_menage(candidat):
    """« decharger » pour un modèle (LM Studio, Ollama) ou si le cœur le dit, sinon « arreter »."""
    action = str(candidat.get('action') or '')
    if 'decharg' in action.lower() or (not action and candidat.get('type') in ('lmstudio', 'ollama')):
        return 'decharger'
    return 'arreter'


# --- Niveau, icône, libellés -------------------------------------------------------------------------------------------

def niveau(pourcent, etat=None):
    """alerte : RAM ≥ seuil ou programme figé ; vigilance : RAM ≥ vigilance ; sinon normal."""
    vigilance, seuil = seuils(etat)
    if figes(etat) or (pourcent is not None and pourcent >= seuil):
        return ALERTE
    if pourcent is not None and pourcent >= vigilance:
        return VIGILANCE
    return NORMAL


def nom_icone(niv):
    return ICONES.get(niv, ICONES[NORMAL])


def etiquette(pourcent):
    """« 75 % » (espace insécable avant le signe, comme en français) ; « -- % » si la RAM est inconnue."""
    if pourcent is None:
        return '-- %'
    return '%d %%' % round(pourcent)


def etiquette_barre(pourcent_ram, cpu=None, gpu=None):
    """Étiquette de la barre du haut : « RAM 77 % · CPU 23 % · GPU 5 % » ; ce qui n'est pas mesuré n'est pas écrit."""
    texte = 'RAM ' + etiquette(pourcent_ram)
    if cpu is not None:
        texte += ' · CPU ' + etiquette(cpu)
    if gpu is not None:
        texte += ' · GPU ' + etiquette(gpu)
    return texte


# plus longue étiquette possible : GTK réserve cette largeur pour que la barre ne bouge pas quand les chiffres changent
ETIQUETTE_LARGEUR = etiquette_barre(100, 100)
ETIQUETTE_LARGEUR_GPU = etiquette_barre(100, 100, 100)     # poste avec une carte graphique qui se mesure

SEUIL_ACTIF_COEURS = 0.5     # un programme n'est cité dans le menu qu'à partir de ce nombre de cœurs


def processeur(etat):
    """Objet `processeur` de `etat --json` (1.4.0), ou {} si le cœur n'en parle pas."""
    p = (etat or {}).get('processeur')
    return p if isinstance(p, dict) else {}


def _decimal(x, chiffres=1):
    return ('%.*f' % (chiffres, x)).replace('.', ',')


def coeurs(x):
    """« 6,2 cœurs » ; « 0,8 cœur » au-dessous de 2."""
    return '%s cœur%s' % (_decimal(x), '' if x < 2 else 's')


def pourcent_cpu(cpu, etat=None):
    """% du processeur à montrer : la mesure locale (moyenne sur 3 s), sinon celle du service ; None si aucune."""
    if cpu is not None:
        return cpu
    p = _nombre(processeur(etat).get('pourcent'), None)
    return p


def ligne_processeur(cpu, etat=None):
    """« Processeur : 23 % · charge 2,4 · 72 °C » ; None sans aucune mesure."""
    pct = pourcent_cpu(cpu, etat)
    if pct is None:
        return None
    texte = 'Processeur : %s' % etiquette(pct)
    p = processeur(etat)
    charge = p.get('charge')
    if isinstance(charge, list) and charge and _nombre(charge[0], None) is not None:
        texte += ' · charge %s' % _decimal(float(charge[0]))
    temperature = _nombre(p.get('temperature'), None)
    if temperature is not None:
        texte += ' · %d\u202f°C' % round(temperature)
    return texte


def plus_actif(etat):
    """Programme le plus actif de `plus_actifs` (1.4.0) s'il utilise au moins 0,5 cœur, sinon None."""
    liste = processeur(etat).get('plus_actifs')
    if not isinstance(liste, list):
        return None
    valides = [a for a in liste if isinstance(a, dict) and _nombre(a.get('coeurs'), None) is not None]
    if not valides:
        return None
    premier = max(valides, key=lambda a: _nombre(a.get('coeurs'), 0))
    return premier if _nombre(premier.get('coeurs'), 0) >= SEUIL_ACTIF_COEURS else None


def ligne_plus_actif(etat):
    """« Plus actif : ffmpeg (6,2 cœurs) » ; None si aucun programme n'utilise au moins 0,5 cœur."""
    a = plus_actif(etat)
    if a is None:
        return None
    return 'Plus actif : %s (%s)' % (a.get('nom') or '?', coeurs(_nombre(a.get('coeurs'), 0)))


def taille_mo(mo):
    """« 3,6 Go » ou « 512 Mo »."""
    mo = _nombre(mo, 0)
    if mo >= 1024:
        return ('%.1f Go' % (mo / 1024)).replace('.', ',')
    return '%d Mo' % round(mo)


def ligne_ram(pourcent, etat=None):
    ram = (etat or {}).get('ram') if isinstance((etat or {}).get('ram'), dict) else {}
    texte = 'RAM : %s' % etiquette(pourcent)
    total, dispo = _nombre(ram.get('total_mo'), 0), _nombre(ram.get('disponible_mo'), None)
    if total > 0 and dispo is not None:
        texte += ' (%s utilisés sur %s)' % (taille_mo(max(total - dispo, 0)), taille_mo(total))
    return texte


def ligne_swap(etat):
    """Ligne d'information du swap, ou None si l'état est inconnu."""
    swap = (etat or {}).get('swap')
    if not isinstance(swap, list):
        return None
    total = sum(_nombre(s.get('taille_mo'), 0) for s in swap if isinstance(s, dict))
    if total <= 0:
        return 'Swap : aucun'
    utilise = sum(_nombre(s.get('utilise_mo'), 0) for s in swap if isinstance(s, dict))
    return 'Swap : %s utilisés sur %s' % (taille_mo(utilise), taille_mo(total))


def titre_fige(programme):
    return '%s (PID %d), %s' % (programme.get('nom') or '?', programme['pid'], taille_mo(programme.get('memoire_mo')))


def ligne_file(nombre, en_cours=None):
    """« File d'attente : 3 travaux (2 en cours) » ; sans `en_cours` (cœur 1.2.x), comme avant."""
    if nombre is None:
        return 'File d\'attente : inconnue'
    if nombre == 0:
        return 'File d\'attente : aucun travail'
    texte = 'File d\'attente : %d %s' % (nombre, 'travaux' if nombre > 1 else 'travail')
    if en_cours:
        texte += ' (%d en cours)' % en_cours
    return texte


def ligne_fuite(liste):
    """« Fuite : python3 (+210 Mo/min) » ; « … et 2 autres » s'il y en a plusieurs ; None sans fuite."""
    if not liste:
        return None
    premiere = liste[0]
    texte = 'Fuite : %s' % (premiere.get('nom') or '?')
    if premiere.get('pente_mo_min') is not None:
        texte += ' (+%s/min)' % taille_mo(premiere['pente_mo_min'])
    if len(liste) > 1:
        texte += ' et %d autre%s' % (len(liste) - 1, 's' if len(liste) > 2 else '')
    return texte


def duree(secondes):
    """« 45 s », « 12 min », « 3 h 05 », « 2 j »."""
    s = int(max(_nombre(secondes, 0), 0))
    if s < 60:
        return '%d s' % s
    if s < 3600:
        return '%d min' % (s // 60)
    if s < 86400:
        return '%d h %02d' % (s // 3600, s % 3600 // 60)
    return '%d j' % (s // 86400)


def ligne_menage(candidats):
    """« Ménage : 2 inactifs (8,5 Go) » ; None s'il n'y a rien à nettoyer."""
    if not candidats:
        return None
    total = sum(_nombre(c.get('memoire_mo'), 0) for c in candidats)
    return 'Ménage : %d inactif%s (%s)' % (len(candidats), 's' if len(candidats) > 1 else '', taille_mo(total))


def titre_candidat(c):
    """« Arrêter Démon Gradle (3,0 Go, inactif depuis 44 min) »."""
    verbe = 'Décharger' if action_menage(c) == 'decharger' else 'Arrêter'
    texte = '%s %s (%s' % (verbe, c.get('nom') or '?', taille_mo(c.get('memoire_mo')))
    if c.get('inactif_depuis_s') is not None:
        texte += ', inactif depuis %s' % duree(c['inactif_depuis_s'])
    return texte + ')'


def commande_menage(identifiant, base=None):
    """`gagarine menage arreter ID` (sans pkexec : le ménage ne touche que les programmes de l'utilisateur)."""
    identifiant = str(identifiant)
    if not identifiant or identifiant.startswith('-') or any(x.isspace() for x in identifiant):
        raise ValueError('identifiant invalide : %r' % identifiant)
    return list(base or ['gagarine']) + ['menage', 'arreter', identifiant]


def tooltip(niv, nb_figes, cpu=None, gpu=None):
    """Infobulle : état de la RAM, puis le processeur (« · processeur 23 % ») quand il est mesuré."""
    if nb_figes:
        texte = 'Gagarine : %d programme%s figé%s' % (nb_figes, 's' if nb_figes > 1 else '', 's' if nb_figes > 1 else '')
    else:
        texte = {NORMAL: 'Gagarine : RAM normale', VIGILANCE: 'Gagarine : RAM en vigilance',
                 ALERTE: 'Gagarine : RAM au seuil'}[niv]
    if cpu is not None:
        texte += ' · processeur %s' % etiquette(cpu)
    if gpu is not None:
        texte += ' · GPU %s' % etiquette(gpu)
    return texte


def utilisation_gpu(cartes):
    """Occupation de la carte graphique la plus active, None si aucune ne se mesure."""
    carte = materiel.carte_principale(cartes)
    return carte.get('utilisation') if carte else None


def lignes_gpu(cartes):
    """Une ligne de menu par carte graphique."""
    return [materiel.ligne_gpu(c) for c in cartes or []]


# --- Contenu du menu ---------------------------------------------------------------------------------------------------
# Le menu est décrit par une liste de tuples comparables : on ne reconstruit les widgets que si cette liste change.
#   ('info', texte)                       ligne grisée
#   ('sep',)                              séparateur
#   ('fige', pid, titre, direct)          sous-menu d'un programme figé (direct : l'utilisateur peut agir sans pkexec)
#   ('action', identifiant, texte)        ligne cliquable
#   ('menage', titre, ((id, titre, action), …))  sous-menu du ménage (une action par candidat, avec confirmation)

def contenu_menu(pourcent, etat, file_etat, utilisateur=None, menage=None, cpu=None, gpus=None):
    elements = [('info', ligne_ram(pourcent, etat))]
    swap = ligne_swap(etat)
    if swap:
        elements.append(('info', swap))
    for ligne in (ligne_processeur(cpu, etat), ligne_plus_actif(etat)):     # 1.4.0 : absentes sans mesure
        if ligne:
            elements.append(('info', ligne))
    elements += [('info', ligne) for ligne in lignes_gpu(gpus)]
    elements.append(('sep',))
    liste = figes(etat)
    if liste:
        elements.append(('info', 'Programmes figés :'))
        for p in liste:
            direct = utilisateur is not None and p.get('utilisateur') == utilisateur
            elements.append(('fige', p['pid'], titre_fige(p), direct))
    else:
        elements.append(('info', 'Aucun programme figé'))
    fuite = ligne_fuite(fuites(etat))
    if fuite:
        elements.append(('info', fuite))
    elements.append(('info', ligne_file(travaux_en_file(file_etat), en_cours_file(file_etat))))
    candidats = candidats_menage(menage)
    if candidats:
        elements.append(('menage', ligne_menage(candidats),
                         tuple((str(c['id']), titre_candidat(c), action_menage(c)) for c in candidats)))
    elements += [('sep',), ('action', 'ouvrir', 'Ouvrir Gagarine'), ('action', 'masquer', 'Masquer l\'indicateur')]
    return elements


def commande_action(action, pid, direct, base=None):
    """Commande pour reprendre ou arrêter un programme : directe s'il est à l'utilisateur, sinon par pkexec."""
    if action not in ('reprendre', 'arreter'):
        raise ValueError('action inconnue : %s' % action)
    if direct:
        return list(base or ['gagarine']) + [action, str(int(pid))]
    return ['pkexec', '/usr/bin/gagarine', action, str(int(pid))]


# --- Surcharge d'autostart ---------------------------------------------------------------------------------------------

def chemin_surcharge(env=None):
    env = os.environ if env is None else env
    config = env.get('XDG_CONFIG_HOME') or os.path.join(env.get('HOME') or os.path.expanduser('~'), '.config')
    return os.path.join(config, 'autostart', IDENTIFIANT_AUTOSTART)


def masque(env=None):
    """Vrai si la surcharge de l'utilisateur contient Hidden=true."""
    try:
        with open(chemin_surcharge(env), encoding='utf-8') as f:
            return any(re.fullmatch(r'Hidden\s*=\s*true', ligne.strip(), re.I) for ligne in f)
    except OSError:
        return False


def masquer(env=None):
    """Écrit la surcharge avec Hidden=true (écriture atomique)."""
    chemin = chemin_surcharge(env)
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    temporaire = chemin + '.tmp'
    with open(temporaire, 'w', encoding='utf-8') as f:
        f.write('[Desktop Entry]\nType=Application\nName=Indicateur Gagarine\nExec=gagarine-indicateur\nHidden=true\n')
    os.replace(temporaire, chemin)


def afficher(env=None):
    """Enlève la surcharge (l'autostart du système reprend la main)."""
    try:
        os.remove(chemin_surcharge(env))
    except FileNotFoundError:
        pass
