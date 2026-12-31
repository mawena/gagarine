"""Page « Processus » (1.6.0) : tous les programmes dans un tableau à trier et à filtrer, avec leur part de la carte graphique."""
import os
import signal

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GObject, Gtk, Pango

from gagarine import materiel as mat
from gagarine import processeur as pr

from . import donnees_materiel as dm
from .outils import PageLarge, confirmer


def _pct(v):
    return '' if v is None else pr.fr(v, 1) + ' %'


# clé, titre, texte, largeur, visible en fenêtre moyenne, visible en fenêtre étroite
COLONNES = (('nom', 'Nom', lambda p: p['nom'], 0, True, True),
            ('pid', 'PID', lambda p: str(p['pid']), 80, True, False),
            ('utilisateur', 'Utilisateur', lambda p: p['utilisateur'], 110, False, False),
            ('memoire_mo', 'Mémoire', lambda p: dm.taille_mo(p['memoire_mo']), 100, True, True),
            ('cpu', 'Processeur', lambda p: _pct(p['cpu']), 110, True, True),
            ('gpu', 'GPU', lambda p: _pct(p['gpu']), 80, True, False),
            ('gpu_mo', 'Mém. vidéo', lambda p: dm.taille_mo(p['gpu_mo']) or '', 110, False, False),
            ('lecture_o_s', 'Lecture', lambda p: mat.debit(p['lecture_o_s']) if p['lecture_o_s'] else '', 110, False, False),
            ('ecriture_o_s', 'Écriture', lambda p: mat.debit(p['ecriture_o_s']) if p['ecriture_o_s'] else '', 110, False, False))
TEXTES = ('nom', 'utilisateur')


def cle_tri(p, cle):
    v = p[cle]
    return v.lower() if cle in TEXTES else -1 if v is None else v


def debut(pid):
    """Instant de démarrage d'un PID (/proc), pour ne jamais arrêter un autre programme qui aurait repris ce numéro."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            return pr.analyser_stat_processus(f.read())['debut']
    except (OSError, ValueError, IndexError):
        return None


class Programme(GObject.Object):
    __gsignals__ = {'change': (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, p):
        super().__init__()
        self.p = p


class PageProcessus(PageLarge):
    def __init__(self, fenetre):
        super().__init__('Processus', 'processus', 'view-list-symbolic')
        self.fenetre, self.source = fenetre, fenetre.source
        self.objets = {}
        self._barre()
        self._tableau()
        self.source.connect('programmes', lambda *_: self.maj())
        self.connect('map', lambda *_: self.source.suivre_programmes('processus', True))
        self.connect('unmap', lambda *_: self.source.suivre_programmes('processus', False))

    def _barre(self):
        barre = Gtk.Box(spacing=10, margin_top=14, margin_bottom=12)
        self.recherche = Gtk.SearchEntry(placeholder_text='Nom, commande, utilisateur ou PID', hexpand=True, max_width_chars=50)
        self.recherche.update_property([Gtk.AccessibleProperty.LABEL], ['Filtrer les programmes'])
        self.recherche.connect('search-changed', lambda *_: self._filtrer())
        self.compte = Gtk.Label(xalign=1)
        self.compte.add_css_class('legende-instrument')
        self.bouton_arreter = Gtk.Button(label='Arrêter', sensitive=False, tooltip_text='Demander au programme choisi de se fermer')
        self.bouton_arreter.connect('clicked', lambda _b: self.demander_arret(signal.SIGTERM))
        self.bouton_forcer = Gtk.Button(label='Forcer l’arrêt', sensitive=False, tooltip_text='Arrêter tout de suite, sans enregistrer')
        self.bouton_forcer.add_css_class('texte-destructif')
        self.bouton_forcer.connect('clicked', lambda _b: self.demander_arret(signal.SIGKILL))
        for w in (self.recherche, self.compte, self.bouton_arreter, self.bouton_forcer):
            barre.append(w)
        self.point_etroit.add_setter(self.compte, 'visible', False)
        self.fixer_en_haut(barre)

    def _tableau(self):
        self.liste = Gio.ListStore(item_type=Programme)
        self.filtre = Gtk.CustomFilter.new(lambda o: dm.correspond(o.p, self.recherche.get_text()))
        self.vue_tableau = Gtk.ColumnView(show_row_separators=False, reorderable=False, vexpand=True)
        self.vue_tableau.add_css_class('data-table')
        self.vue_tableau.update_property([Gtk.AccessibleProperty.LABEL], ['Programmes'])
        self.colonnes_tableau = {}
        for cle, titre, texte, largeur, moyenne, etroite in COLONNES:
            c = Gtk.ColumnViewColumn(title=titre, factory=self._fabrique(cle, texte), resizable=True, expand=cle == 'nom')
            if largeur:
                c.set_fixed_width(largeur)
            c.set_sorter(Gtk.CustomSorter.new(lambda a, b, _d, k=cle: self._comparer(a, b, k)))
            for point, garde in ((self.point_moyen, moyenne), (self.point_etroit, etroite)):
                if not garde:
                    point.add_setter(c, 'visible', False)
            self.vue_tableau.append_column(c)
            self.colonnes_tableau[cle] = c
        self.tries = Gtk.SortListModel(model=Gtk.FilterListModel(model=self.liste, filter=self.filtre), sorter=self.vue_tableau.get_sorter())
        self.choix = Gtk.SingleSelection(model=self.tries, autoselect=False, can_unselect=True)
        self.choix.connect('notify::selected-item', lambda *_: self._choix_change())
        self.vue_tableau.set_model(self.choix)
        self.vue_tableau.sort_by_column(self.colonnes_tableau['memoire_mo'], Gtk.SortType.DESCENDING)
        # le tableau a son propre défilement (il ne crée que les lignes visibles) : il prend la place de celui de la page
        self.defilement.set_child(None)
        self.defilement.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.defilement.set_child(self.vue_tableau)
        self.defilement.add_css_class('tableau-processus')

    @staticmethod
    def _comparer(a, b, cle):
        x, y = cle_tri(a.p, cle), cle_tri(b.p, cle)
        return (x > y) - (x < y) or (a.p['pid'] > b.p['pid']) - (a.p['pid'] < b.p['pid'])

    @staticmethod
    def _fabrique(cle, texte):
        f = Gtk.SignalListItemFactory()

        def creer(_f, case):
            e = Gtk.Label(xalign=0 if cle in TEXTES else 1, ellipsize=Pango.EllipsizeMode.END)
            if cle not in TEXTES:
                e.add_css_class('numeric')
            case.set_child(e)

        def lier(_f, case):
            objet, e = case.get_item(), case.get_child()

            def ecrire(o):
                t = texte(o.p)
                if e.get_label() != t:
                    e.set_label(t)
            ecrire(objet)
            if cle == 'nom':
                e.set_tooltip_text((objet.p['commande'] or objet.p['nom'])[:300])
            case.lien = objet.connect('change', ecrire)

        def delier(_f, case):
            case.get_item().disconnect(case.lien)
        f.connect('setup', creer)
        f.connect('bind', lier)
        f.connect('unbind', delier)
        return f

    def _filtrer(self):
        self.filtre.changed(Gtk.FilterChange.DIFFERENT)
        self._compter()

    def _compter(self):
        n, total = self.tries.get_n_items(), len(self.objets)
        self.compte.set_label(f'{total} programmes' if n == total else f'{n} sur {total}')

    def maj(self):
        """Met à jour les lignes sur place : la sélection et le défilement restent où ils sont."""
        if not self.get_mapped():
            return
        recus = {(p['pid'], p['debut']): p for p in self.source.programmes or []}
        for i in range(self.liste.get_n_items() - 1, -1, -1):
            o = self.liste.get_item(i)
            if (o.p['pid'], o.p['debut']) not in recus:
                self.liste.remove(i)
        nouveaux = []
        for cle, p in recus.items():
            o = self.objets.get(cle)
            if o is None:
                o = Programme(p)
                nouveaux.append(o)
            else:
                o.p = p
                o.emit('change')
            recus[cle] = o
        self.objets = recus
        self.liste.splice(self.liste.get_n_items(), 0, nouveaux)
        self.vue_tableau.get_sorter().changed(Gtk.SorterChange.DIFFERENT)
        self._compter()
        self._choix_change()

    # --- arrêt ---
    def choisi(self):
        o = self.choix.get_selected_item()
        return o.p if o is not None else None

    def _choix_change(self):
        p = self.choisi()
        a_moi = p is not None and p['uid'] == os.getuid()
        for b in (self.bouton_arreter, self.bouton_forcer):
            b.set_sensitive(a_moi)

    def demander_arret(self, sig):
        p = self.choisi()
        if p is None:
            return None
        force = sig == signal.SIGKILL
        corps = (f'PID {p["pid"]}. ' + ('Le travail non enregistré sera perdu.' if force else
                                        'Le programme est prié de se fermer ; il peut demander d’enregistrer.'))
        return confirmer(self.fenetre, f'{"Forcer l’arrêt de" if force else "Arrêter"} « {p["nom"]} » ?', corps,
                         'Forcer l’arrêt' if force else 'Arrêter', lambda: self.arreter(p, sig))

    def arreter(self, p, sig):
        try:
            if debut(p['pid']) != p['debut']:
                raise ProcessLookupError
            os.kill(p['pid'], sig)
        except ProcessLookupError:
            self.fenetre.toast(f'« {p["nom"]} » était déjà terminé')
        except PermissionError:
            self.fenetre.toast(f'« {p["nom"]} » ne vous appartient pas : arrêt refusé')
        else:
            self.fenetre.toast(f'Arrêt demandé à « {p["nom"]} »')
        self.source.mesurer_programmes()
