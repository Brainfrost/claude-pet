"""Schriftarten je System. Segoe UI und Consolas gibt es auf dem Mac nicht – Qt sucht dann bei jedem
Aufruf eine Ersatzschrift (mehrere hundert ms, das Pet ruckelt)."""
import sys

if sys.platform == "darwin":
    UI = "Helvetica Neue"
    MONO = "Menlo"
else:
    UI = "Segoe UI"
    MONO = "Consolas"
