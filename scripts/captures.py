#!/usr/bin/env python3
"""Captures de l'interface avec des données d'exemple (docs/captures), sans toucher au poste.

    xvfb-run -a -s "-screen 0 1900x1200x24" dbus-run-session -- env GDK_BACKEND=x11 python3 scripts/captures.py DOSSIER [LARGEUR] [HAUTEUR] [clair|sombre] [page…]
"""
import json
import math
import os
import random
import sys
import time
from collections import deque

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RACINE)
os.environ['GAGARINE_COMMANDE'] = os.path.join(RACINE, 'tests', 'donnees_interface', 'faux-gagarine')
os.environ.setdefault('FAUX_MODE', 'normal')
import gi  # noqa: E402

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from gagarine.interface.application import charger_styles  # noqa: E402
from gagarine.interface.fenetre import PAGES, Fenetre  # noqa: E402
from gagarine.interface.source import Source  # noqa: E402

DONNEES = os.path.join(RACINE, 'tests', 'donnees_interface')


def lire(nom):
    with open(os.path.join(DONNEES, nom), encoding='utf-8') as f:
        return json.load(f)


class SourceExemple(Source):
    """Matériel et programmes d'exemple, avec cinq minutes de courbes déjà tracées."""

    def __init__(self):
        super().__init__()
        random.seed(4)
        self.exemple = lire('materiel.json')
        self.exemple_programmes = lire('programmes.json')
        self.cpu_coeurs = [random.uniform(4, 60) for _ in range(16)]
        self.chemin_stat = '/inexistant'
        self.cpu_pourcent = 23.4
        self.cpu_historique = self.courbe(23.4, 12)

    @staticmethod
    def courbe(v, ampleur=None):
        t, phase = time.monotonic(), random.uniform(0, 6)
        ampleur = v * 0.5 if ampleur is None else ampleur
        return deque((t - i, max(0, v + ampleur * (math.sin(i / 23 + phase) - math.sin(phase)) * 0.6 + (random.uniform(-0.2, 0.2) * ampleur if i else 0)))
                     for i in range(300, -1, -1))

    def lire_ram(self):
        super().lire_ram()
        if len(self.historique) < 5 and self.ram_pourcent:
            self.historique = self.courbe(self.ram_pourcent, 6)

    def mesurer_materiel(self):
        if self.materiel is None:
            self.appliquer_materiel(self.exemple)
            self.courbes = {k: self.courbe(p[-1][1]) for k, p in self.courbes.items()}
            self.courbes['cpu:temperature'] = self.courbe(58, 6)
            self.emit('materiel')

    def mesurer_programmes(self):
        if self._demandeurs:
            self.programmes = self.exemple_programmes
            self.emit('programmes')


def tourner(secondes):
    fin = time.monotonic() + secondes
    while time.monotonic() < fin:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.01)


def capturer(fenetre, chemin):
    dessin = Gtk.WidgetPaintable.new(fenetre)
    noeud = None
    while noeud is None:            # rien à lire tant que la fenêtre n'est pas redessinée
        tourner(0.05)
        cliche = Gtk.Snapshot()
        dessin.snapshot(cliche, fenetre.get_width(), fenetre.get_height())
        noeud = cliche.to_node()
    fenetre.get_renderer().render_texture(noeud, None).save_to_png(chemin)


def main(dossier, largeur='1440', hauteur='900', theme='clair', *pages):
    os.makedirs(dossier, exist_ok=True)
    app = Adw.Application(application_id='cloud.mawena.gagarine.captures')
    app.register(None)
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK if theme == 'sombre' else Adw.ColorScheme.FORCE_LIGHT)
    charger_styles()
    f = Fenetre(app, SourceExemple())
    f.set_default_size(int(largeur), int(hauteur))
    f.present()
    tourner(1.5)
    for page in pages or PAGES:
        f.aller_a(page)
        tourner(0.6)
        capturer(f, os.path.join(dossier, f'{page}-{largeur}-{theme}.png'))
    f.source.arreter()


if __name__ == '__main__':
    main(*sys.argv[1:])
