"""Pages « Matériel » (1.6.0) : processeur, mémoire, carte graphique, disques, réseau et batterie.

Chaque appareil est un bloc : son nom, une carte par grandeur (lecture et cinq dernières minutes), puis sa fiche. Une page
ne se redessine que si elle est visible ; les textes et les valeurs viennent de donnees_materiel.py."""
import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk

from gagarine import materiel as mat
from gagarine import processeur as pr

from . import donnees_materiel as dm
from .apercu import lecture, ligne_info
from .graphiques import CourbeSimple, Palette, Puce, Repartition
from .outils import ListeEncadree, PageLarge, Section, ligne_vide, synchroniser


def grille(maxi, espace=14, homogene=True):
    """Grille fluide : autant de colonnes égales que la largeur le permet, `maxi` au plus."""
    g = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=homogene, min_children_per_line=1,
                    max_children_per_line=maxi, column_spacing=espace, row_spacing=espace, valign=Gtk.Align.START)
    g.add_css_class('grille')
    return g


def poser(g, widget):
    """Ajoute un widget à une grille, sans que la case prenne le focus du clavier."""
    case = Gtk.FlowBoxChild(child=widget, focusable=False)
    g.append(case)
    return case


class CarteMesure(Gtk.Box):
    """Une grandeur : titre, grande lecture, détail et courbe des cinq dernières minutes."""

    def __init__(self, palette, titre, jeton, maxi=100, texte_axe=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=250)
        for c in ('card', 'panneau', 'mesure'):
            self.add_css_class(c)
        self.nom = titre
        self.titre = Gtk.Label(label=titre, xalign=0, wrap=True, max_width_chars=24)
        self.titre.add_css_class('titre-mesure')
        self.valeur = Gtk.Label(label=lecture('—', ''), use_markup=True, xalign=0)
        self.valeur.add_css_class('lecture')
        self.detail = Gtk.Label(xalign=0, wrap=True, max_width_chars=30)
        self.detail.add_css_class('legende-instrument')
        self.courbe = CourbeSimple(palette, jeton, maxi, texte_axe)
        for w in (self.titre, self.valeur, self.detail, self.courbe):
            self.append(w)

    def maj(self, texte, detail, points):
        """texte : « 12 % », « 3,4 Mo/s » ; detail : phrase courte ou ''."""
        self.valeur.set_markup(lecture(*dm.separer(texte)))
        self.detail.set_label(detail or ' ')
        self.courbe.maj(points or (), f'{self.nom} sur cinq minutes, en ce moment {texte}')


class Fiche(Gtk.FlowBox):
    """Fiche technique : libellé au-dessus de sa valeur, en colonnes ; une valeur inconnue (None) n'est pas montrée."""

    def __init__(self, maxi=4):
        super().__init__(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, min_children_per_line=1,
                         max_children_per_line=maxi, column_spacing=20, row_spacing=14)
        for c in ('card', 'panneau', 'fiche'):
            self.add_css_class(c)
        self.valeurs = {}

    def maj(self, lignes):
        lignes = [(t, v) for t, v in lignes if v not in (None, '')]
        if [t for t, _ in lignes] != list(self.valeurs):
            self.remove_all()
            self.valeurs = {}
            for titre, _ in lignes:
                boite = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, width_request=150)
                nom = Gtk.Label(label=titre, xalign=0, wrap=True, max_width_chars=24)
                nom.add_css_class('legende-instrument')
                valeur = Gtk.Label(xalign=0, wrap=True, wrap_mode=2, max_width_chars=26, selectable=True, focusable=False)
                valeur.add_css_class('valeur-fiche')
                boite.append(nom)
                boite.append(valeur)
                poser(self, boite)
                self.valeurs[titre] = valeur
        for titre, texte in lignes:
            if self.valeurs[titre].get_label() != texte:
                self.valeurs[titre].set_label(texte)
        self.set_visible(bool(lignes))


class Bloc(Section):
    """Un appareil : cartes de mesure (`carte(...)`) puis fiche."""

    def __init__(self, palette, titre, cartes=4):
        super().__init__(titre)
        self.palette = palette
        self.grille = self.ajouter(grille(cartes))
        self.cartes = {}
        self.fiche = self.ajouter(Fiche())

    def carte(self, cle, titre, jeton, maxi=100, texte_axe=None):
        self.cartes[cle] = c = CarteMesure(self.palette, titre, jeton, maxi, texte_axe)
        c.case = poser(self.grille, c)
        return c

    def maj_carte(self, cle, valeur, texte, detail, points):
        """Une grandeur que l'appareil ne donne pas n'a pas de carte."""
        c = self.cartes[cle]
        c.case.set_visible(valeur is not None)
        if valeur is not None:
            c.maj(texte, detail, points)

    def maj_grille(self):
        """Les cartes montrées se partagent toute la largeur."""
        n = sum(c.case.get_visible() for c in self.cartes.values())
        self.grille.set_visible(n > 0)
        self.grille.set_max_children_per_line(max(1, n))


class PageMateriel(PageLarge):
    """Page relue à chaque mesure, seulement quand elle est à l'écran."""

    def __init__(self, fenetre, titre, nom, icone):
        super().__init__(titre, nom, icone)
        self.fenetre, self.source = fenetre, fenetre.source
        self.palette = Palette()
        self.add(self.palette)
        self.construire()
        self.source.connect('materiel', lambda *_: self.actualiser())
        self.connect('map', lambda *_: self.actualiser())

    def construire(self):
        pass

    def actualiser(self):
        if self.source.materiel and self.get_mapped():
            self.maj(self.source.materiel)

    def points(self, cle):
        return self.source.courbes.get(cle, ())


class PageAppareils(PageMateriel):
    """Page d'une famille d'appareils (cartes graphiques, disques…) : un bloc par appareil, ou une phrase s'il n'y en a pas."""

    VIDE = ('', '', '')     # icône, titre, phrase

    def construire(self):
        self.blocs = {}
        self.boite = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=32)
        self.add(self.boite)
        self.vide = ListeEncadree()
        self.vide.add(ligne_vide(self.VIDE[1], self.VIDE[2], self.VIDE[0]))
        self.vide.set_visible(False)
        self.add(self.vide)

    def maj_blocs(self, appareils):
        cles = [a['id'] for a in appareils]
        if cles != list(self.blocs):
            for b in self.blocs.values():
                self.boite.remove(b)
            self.blocs = {c: self.blocs.get(c) or self.creer_bloc(a) for c, a in zip(cles, appareils)}
            for b in self.blocs.values():
                self.boite.append(b)
        self.vide.set_visible(not appareils)
        self.boite.set_visible(bool(appareils))
        for a in appareils:
            self.maj_bloc(self.blocs[a['id']], a)
            self.blocs[a['id']].maj_grille()


def _axe_debit(v):
    return mat.debit(v).replace(',0 ', ' ') if v else '0'


# --- processeur -------------------------------------------------------------------------------------------------------
class PageProcesseur(PageMateriel):
    def __init__(self, fenetre):
        super().__init__(fenetre, 'Processeur', 'processeur', 'power-profile-performance-symbolic')

    def construire(self):
        self.bloc = Bloc(self.palette, 'Processeur')
        self.bloc.carte('utilisation', 'Utilisation', 'gagarine_cpu')
        self.bloc.carte('temperature', 'Température', 'gagarine_cpu', 100, lambda v: f'{v:g} °C')
        self.add(self.bloc)
        self.section_coeurs = Section('Chaque cœur logique', 'Cinq dernières minutes, de 0 à 100 %.')
        self.grille_coeurs = self.section_coeurs.ajouter(grille(8, 10))
        self.coeurs = []
        self.add(self.section_coeurs)

    def maj(self, m):
        s, fixe, proc = self.source, m['processeur'] or {}, self.source.processeur() or {}
        self.bloc.set_titre(fixe.get('modele') or 'Processeur')
        frequence = proc.get('frequence_mhz')
        if s.cpu_pourcent is not None:
            self.bloc.maj_carte('utilisation', s.cpu_pourcent, dm.pourcent(s.cpu_pourcent),
                                f'{pr.fr(frequence / 1000, 2)} GHz en moyenne' if frequence else '', s.cpu_historique)
        t = proc.get('temperature')
        critique = proc.get('temperature_critique')
        self.bloc.maj_carte('temperature', t, f'{pr.fr(t or 0, 0)} °C', f'limite {pr.fr(critique, 0)} °C' if critique else '',
                            self.points('cpu:temperature'))
        self.bloc.maj_grille()
        self.bloc.fiche.maj(dm.fiche_processeur(fixe, proc, m['ventilateurs'], m['allume_depuis_s']))
        if len(s.cpu_coeurs) != len(self.coeurs):
            self.grille_coeurs.remove_all()
            self.coeurs = [self._coeur(i) for i in range(len(s.cpu_coeurs))]
        self.section_coeurs.set_visible(bool(self.coeurs))
        for i, (valeur, courbe) in enumerate(self.coeurs):
            valeur.set_label(dm.pourcent(s.cpu_coeurs[i]))
            courbe.maj(self.points(f'coeur:{i}'), f'Cœur {i} : {dm.pourcent(s.cpu_coeurs[i])}')

    def _coeur(self, i):
        carte = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, width_request=118)
        carte.add_css_class('card')
        carte.add_css_class('coeur')
        tete = Gtk.Box()
        nom = Gtk.Label(label=f'Cœur {i}', xalign=0, hexpand=True)
        nom.add_css_class('legende-instrument')
        valeur = Gtk.Label(xalign=1)
        valeur.add_css_class('valeur-coeur')
        tete.append(nom)
        tete.append(valeur)
        courbe = CourbeSimple(self.palette, 'gagarine_cpu', mini=True)
        carte.append(tete)
        carte.append(courbe)
        poser(self.grille_coeurs, carte)
        return valeur, courbe


# --- mémoire ----------------------------------------------------------------------------------------------------------
class PageMemoire(PageMateriel):
    PARTS = (('programmes_mo', 'Programmes', 'gagarine_ram', 1.0), ('cache_mo', 'Cache, libérable au besoin', 'gagarine_ram', 0.4),
             ('libre_mo', 'Libre', None, 0.14))

    def __init__(self, fenetre):
        super().__init__(fenetre, 'Mémoire', 'memoire', 'media-flash-symbolic')

    def construire(self):
        self.bloc = Bloc(self.palette, 'Mémoire du poste')
        self.bloc.carte('ram', 'Mémoire vive', 'gagarine_ram')
        self.bloc.carte('swap', 'Swap', 'gagarine_ram')
        carte = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        carte.add_css_class('card')
        carte.add_css_class('panneau')
        titre = Gtk.Label(label='À quoi elle sert', xalign=0)
        titre.add_css_class('titre-mesure')
        carte.append(titre)
        self.repartition = Repartition(self.palette)
        carte.append(self.repartition)
        legende = grille(3, 16, homogene=False)
        self.legendes = {}
        for cle, _nom, jeton, alpha in self.PARTS:
            ligne = Gtk.Box(spacing=8)
            ligne.append(Puce(self.palette, jeton, alpha))
            self.legendes[cle] = Gtk.Label(xalign=0)
            ligne.append(self.legendes[cle])
            poser(legende, ligne)
        carte.append(legende)
        self.bloc.corps.insert_child_after(carte, self.bloc.grille)
        self.add(self.bloc)
        self.section_barrettes = Section('Barrettes installées')
        self.liste, self.lignes = self.section_barrettes.ajouter(ListeEncadree()), {}
        self.add(self.section_barrettes)

    def maj(self, liste):
        m, s = liste['memoire'], self.source
        if s.ram_pourcent is not None:
            self.bloc.maj_carte('ram', s.ram_pourcent, dm.pourcent(s.ram_pourcent),
                                f'{dm.taille_mo(s.ram_total_mo - s.ram_dispo_mo)} sur {dm.taille_mo(s.ram_total_mo)}', s.historique)
        total, utilise = m.get('swap_total_mo'), m.get('swap_utilise_mo')
        part = dm.partie(utilise, total)
        self.bloc.maj_carte('swap', part, dm.pourcent(part), f'{dm.taille_mo(utilise)} sur {dm.taille_mo(total)}', self.points('swap'))
        self.bloc.maj_grille()
        self.bloc.fiche.maj(dm.fiche_memoire(m))
        parts = [(m.get(cle) or 0, jeton, alpha) for cle, _n, jeton, alpha in self.PARTS]
        textes = [f'{nom} : {dm.taille_mo(m.get(cle) or 0)}' for cle, nom, _j, _a in self.PARTS]
        self.repartition.maj(parts, ' ; '.join(textes))
        for (cle, *_), texte in zip(self.PARTS, textes):
            self.legendes[cle].set_label(texte)
        barrettes = {f'{i}': b for i, b in enumerate(m['barrettes'])}
        self.section_barrettes.set_visible(bool(barrettes))
        synchroniser(self.liste, self.lignes, list(barrettes),
                     lambda c: ligne_info(*dm.titre_barrette(barrettes[c]), icone='media-flash-symbolic'), lambda *_: None)


# --- cartes graphiques ------------------------------------------------------------------------------------------------
class PageGpu(PageAppareils):
    VIDE = ('video-display-symbolic', 'Aucune carte graphique détectée',
            'Les serveurs et les machines virtuelles n’en ont souvent pas.')

    def __init__(self, fenetre):
        super().__init__(fenetre, 'Carte graphique', 'gpu', 'video-display-symbolic')

    def construire(self):
        super().construire()
        self.section_programmes = Section('Programmes qui s’en servent',
                                          'Vos programmes seulement : Linux ne montre pas ceux des autres utilisateurs.')
        self.liste, self.lignes = self.section_programmes.ajouter(ListeEncadree()), {}
        self.section_programmes.set_visible(False)
        self.add(self.section_programmes)
        self.source.connect('programmes', lambda *_: self.maj_programmes())
        self.connect('map', lambda *_: self.source.suivre_programmes('gpu', True))
        self.connect('unmap', lambda *_: self.source.suivre_programmes('gpu', False))

    def creer_bloc(self, g):
        b = Bloc(self.palette, g['nom'])
        b.carte('utilisation', 'Utilisation', 'gagarine_gpu')
        b.carte('memoire', 'Mémoire vidéo', 'gagarine_gpu')
        b.carte('temperature', 'Température', 'gagarine_gpu', 100, lambda v: f'{v:g} °C')
        b.carte('puissance', 'Puissance', 'gagarine_gpu', dm.haut_rond, lambda v: f'{v:g} W')
        return b

    def maj_bloc(self, b, g):
        b.set_titre(g['nom'])
        b.set_description(dm.nature_gpu(g))
        cle = f'gpu:{g["id"]}:'
        mem, tot = g.get('memoire_utilisee_mo'), g.get('memoire_totale_mo')
        part = dm.partie(mem, tot)
        t, tc, p, pm = (g.get(k) for k in ('temperature_c', 'temperature_critique_c', 'puissance_w', 'puissance_max_w'))
        b.maj_carte('utilisation', g.get('utilisation'), dm.pourcent(g.get('utilisation')), dm.fr(g.get('frequence_mhz'), 0, ' MHz'),
                    self.points(cle + 'utilisation'))
        b.maj_carte('memoire', part, dm.pourcent(part), f'{dm.taille_mo(mem)} sur {dm.taille_mo(tot)}', self.points(cle + 'memoire'))
        b.maj_carte('temperature', t, f'{pr.fr(t or 0, 0)} °C', f'limite {pr.fr(tc, 0)} °C' if tc else '', self.points(cle + 'temperature'))
        b.maj_carte('puissance', p, f'{pr.fr(p or 0, 1)} W', f'limite {pr.fr(pm, 0)} W' if pm else '', self.points(cle + 'puissance'))
        b.fiche.maj(dm.fiche_gpu(g))

    def maj(self, m):
        self.maj_blocs(m['gpus'])
        if not m['gpus']:
            self.section_programmes.set_visible(False)

    def maj_programmes(self):
        if not self.get_mapped() or not (self.source.materiel or {}).get('gpus'):
            return
        progs = {p['pid']: p for p in dm.programmes_gpu(self.source.programmes)}

        def maj(pid, ligne):
            p = progs[pid]
            ligne.valeur.set_label(f'{pr.fr(p["gpu"] or 0, 1)} % · {dm.taille_mo(p["gpu_mo"] or 0)}')
            ligne.valeur.set_visible(True)
        synchroniser(self.liste, self.lignes, list(progs), lambda pid: ligne_info(
            progs[pid]['nom'], f'PID {pid} · {progs[pid]["utilisateur"]}'), maj)
        self.section_programmes.set_visible(bool(progs))


# --- disques ----------------------------------------------------------------------------------------------------------
class PageDisques(PageAppareils):
    VIDE = ('drive-harddisk-symbolic', 'Aucun disque détecté', 'Ce poste ne publie pas de disque physique.')

    def __init__(self, fenetre):
        super().__init__(fenetre, 'Disques', 'disques', 'drive-harddisk-symbolic')

    def creer_bloc(self, d):
        b = Bloc(self.palette, d['nom'])
        b.carte('lecture_o_s', 'Lecture', 'gagarine_disque', dm.haut_echelle, _axe_debit)
        b.carte('ecriture_o_s', 'Écriture', 'gagarine_disque', dm.haut_echelle, _axe_debit)
        b.carte('activite', 'Temps occupé', 'gagarine_disque')
        b.liste, b.lignes = ListeEncadree(), {}
        b.ajouter(b.liste)
        return b

    def maj_bloc(self, b, d):
        for k in ('lecture_o_s', 'ecriture_o_s'):
            b.maj_carte(k, d[k], mat.debit(d[k]), '', self.points(f'disque:{d["id"]}:{k}'))
        b.maj_carte('activite', d['activite'], dm.pourcent(d['activite']), '', self.points(f'disque:{d["id"]}:activite'))
        b.fiche.maj(dm.fiche_disque(d))
        volumes = {v['montage']: v for v in d['volumes']}

        def creer(montage):
            v = volumes[montage]
            ligne = ligne_info('Système' if montage == '/' else montage, f'{v["peripherique"]} · {v["systeme"]}')
            ligne.barre = Gtk.LevelBar(min_value=0, max_value=100, valign=Gtk.Align.CENTER, width_request=110)
            for nom in ('low', 'high', 'full'):
                ligne.barre.remove_offset_value(nom)
            ligne.barre.add_css_class('jauge-volume')
            ligne.add_suffix(ligne.barre)
            return ligne

        def maj(montage, ligne):
            v = volumes[montage]
            pct = dm.partie(v['utilise_octets'], v['utilise_octets'] + v['libre_octets']) or 0
            ligne.barre.set_value(pct)
            for c in ('vigilance', 'alerte'):
                ligne.barre.remove_css_class(c)
            if dm.niveau_volume(pct):
                ligne.barre.add_css_class(dm.niveau_volume(pct))
            ligne.valeur.set_label(f'{dm.pourcent(pct)} · {mat.octets(v["libre_octets"])} libres')
            ligne.valeur.set_visible(True)
        synchroniser(b.liste, b.lignes, list(volumes), creer, maj)
        b.liste.set_visible(bool(volumes))

    def maj(self, m):
        self.maj_blocs(m['disques'])


# --- réseau -----------------------------------------------------------------------------------------------------------
class PageReseau(PageAppareils):
    VIDE = ('network-wired-symbolic', 'Aucune carte réseau détectée', 'Branchez un câble ou activez le Wi-Fi.')

    def __init__(self, fenetre):
        super().__init__(fenetre, 'Réseau', 'reseau', 'network-transmit-receive-symbolic')

    def creer_bloc(self, r):
        b = Bloc(self.palette, f'{r["type"]} ({r["id"]})')
        b.carte('reception_o_s', 'Réception', 'gagarine_reseau', dm.haut_echelle, _axe_debit)
        b.carte('envoi_o_s', 'Envoi', 'gagarine_reseau', dm.haut_echelle, _axe_debit)
        return b

    def maj_bloc(self, b, r):
        b.set_description(None if r['connectee'] else 'Non connectée.')
        for k in ('reception_o_s', 'envoi_o_s'):
            b.maj_carte(k, r[k] if r['connectee'] else None, mat.debit(r[k]), '', self.points(f'reseau:{r["id"]}:{k}'))
        b.fiche.maj(dm.fiche_reseau(r))

    def maj(self, m):
        self.maj_blocs(sorted(m['reseau'], key=lambda r: not r['connectee']))


# --- batterie ---------------------------------------------------------------------------------------------------------
class PageBatterie(PageAppareils):
    VIDE = ('battery-symbolic', 'Pas de batterie', 'Ce poste fonctionne seulement sur secteur.')

    def __init__(self, fenetre):
        super().__init__(fenetre, 'Batterie', 'batterie', 'battery-symbolic')

    def creer_bloc(self, b):
        bloc = Bloc(self.palette, b['nom'])
        bloc.carte('charge', 'Charge', 'gagarine_batterie')
        bloc.carte('puissance', 'Puissance', 'gagarine_batterie', dm.haut_rond, lambda v: f'{v:g} W')
        return bloc

    def maj_bloc(self, bloc, b):
        bloc.set_description(dm.phrase_batterie(b))
        cle = f'batterie:{b["id"]}:'
        bloc.maj_carte('charge', b['charge'], dm.pourcent(b['charge']), '', self.points(cle + 'charge'))
        sens = {'Discharging': 'consommée par le poste', 'Charging': 'reçue du chargeur'}.get(b['statut'], '')
        bloc.maj_carte('puissance', b['puissance_w'], f'{pr.fr(b["puissance_w"] or 0, 1)} W', sens, self.points(cle + 'puissance'))
        bloc.fiche.maj(dm.fiche_batterie(b))

    def maj(self, m):
        self.maj_blocs(m['batteries'])
