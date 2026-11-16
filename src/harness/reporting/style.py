"""Dependency-free report and spreadsheet presentation constants."""

# Couleurs de structure partagées entre rapports et classeurs.
TEXT = (60, 60, 60)
HEADER_SIG = (150, 150, 150)
GRID = (200, 200, 200)

# Bandeau d’en-tête et zébrage des tableaux.
HEADER_BG = (240, 240, 240)
ZEBRA_BG = (248, 248, 252)

# Thèmes communs à la couverture PDF et aux annexes Excel.
THEMES = {
    "rouge": {"bg": (255, 230, 230), "fg": (180, 0, 0), "border": (255, 150, 150)},
    "vert": {"bg": (230, 255, 230), "fg": (0, 100, 0), "border": (150, 220, 150)},
    "bleu": {"bg": (230, 245, 255), "fg": (0, 60, 150), "border": (150, 190, 255)},
    "jaune": {"bg": (255, 250, 220), "fg": (150, 100, 0), "border": (255, 220, 120)},
    "violet": {"bg": (245, 230, 255), "fg": (80, 0, 120), "border": (200, 150, 255)},
    "orange": {"bg": (255, 240, 220), "fg": (180, 80, 0), "border": (255, 180, 100)},
}

SIGNATURE = "Data Explorer"


def hex_of(rgb):
    """Triplet RGB (0-255) -> chaîne hex 6 caractères, sans '#' (ex: 'A0B1C2')."""
    r, g, b = rgb
    return f"{r:02X}{g:02X}{b:02X}"


def argb_of(rgb):
    """Triplet RGB -> ARGB 8 caractères opaque, format attendu par openpyxl."""
    return "FF" + hex_of(rgb)
