"""Shared PDF palette, code themes and alert/emoji vocabulary."""

from reportlab.lib import colors

C = {
    "text": colors.Color(60 / 255, 60 / 255, 60 / 255),
    "h1": colors.Color(20 / 255, 40 / 255, 80 / 255),
    "h2": colors.Color(50 / 255, 90 / 255, 150 / 255),
    "h3": colors.Color(40 / 255, 40 / 255, 40 / 255),
    "h4": colors.Color(70 / 255, 70 / 255, 70 / 255),
    "h5": colors.Color(90 / 255, 90 / 255, 90 / 255),
    "h6": colors.Color(110 / 255, 110 / 255, 110 / 255),
    "link": colors.Color(0 / 255, 102 / 255, 204 / 255),
    "code_bg": colors.Color(245 / 255, 245 / 255, 245 / 255),
    "code_text": colors.Color(50 / 255, 50 / 255, 50 / 255),
    "quote_bar": colors.Color(200 / 255, 200 / 255, 200 / 255),
    "quote_text": colors.Color(100 / 255, 100 / 255, 100 / 255),
    "check_done": colors.Color(40 / 255, 160 / 255, 40 / 255),
    "check_todo": colors.Color(180 / 255, 180 / 255, 180 / 255),
    "hr": colors.Color(200 / 255, 200 / 255, 200 / 255),
    "strikethrough": colors.Color(150 / 255, 150 / 255, 150 / 255),
    "header_sig": colors.Color(150 / 255, 150 / 255, 150 / 255),
}


CODE_THEMES = {
    "sql": {"bg": (20, 20, 20), "fg": (50, 255, 50)},
    "bash": {"bg": (20, 20, 20), "fg": (50, 255, 50)},
    "shell": {"bg": (20, 20, 20), "fg": (50, 255, 50)},
    "sh": {"bg": (20, 20, 20), "fg": (50, 255, 50)},
    "terminal": {"bg": (20, 20, 20), "fg": (50, 255, 50)},
    "python": {"bg": (40, 44, 52), "fg": (171, 178, 191)},
    "py": {"bg": (40, 44, 52), "fg": (171, 178, 191)},
    "json": {"bg": (40, 44, 52), "fg": (230, 192, 123)},
    "yaml": {"bg": (40, 44, 52), "fg": (198, 120, 221)},
    "yml": {"bg": (40, 44, 52), "fg": (198, 120, 221)},
    "xml": {"bg": (40, 44, 52), "fg": (224, 108, 117)},
    "html": {"bg": (40, 44, 52), "fg": (224, 108, 117)},
    "css": {"bg": (40, 44, 52), "fg": (86, 182, 194)},
    "javascript": {"bg": (40, 44, 52), "fg": (229, 192, 123)},
    "js": {"bg": (40, 44, 52), "fg": (229, 192, 123)},
    "typescript": {"bg": (40, 44, 52), "fg": (86, 182, 194)},
    "ts": {"bg": (40, 44, 52), "fg": (86, 182, 194)},
    "schema": {"bg": (10, 25, 47), "fg": (100, 255, 218)},
    "flow": {"bg": (10, 25, 47), "fg": (100, 255, 218)},
    "tree": {"bg": (40, 50, 70), "fg": (200, 230, 255)},
    "mermaid": {"bg": (245, 245, 255), "fg": (60, 60, 120)},
    "diff": {"bg": (30, 30, 30), "fg": (200, 200, 200)},
    "text": {"bg": (245, 245, 245), "fg": (60, 60, 60)},
    "default": {"bg": (40, 44, 52), "fg": (200, 200, 200)},
}


EMOJI_MAP = {
    ":white_check_mark:": "✔",
    ":x:": "✘",
    ":warning:": "⚠",
    ":bulb:": "☀",
    ":memo:": "✎",
    ":rocket:": "⇒",
    ":heavy_check_mark:": "✔",
    ":heavy_multiplication_x:": "✖",
    ":arrow_right:": "→",
    ":arrow_left:": "←",
    ":arrow_up:": "↑",
    ":arrow_down:": "↓",
    ":star:": "★",
    ":fire:": "⚡",
    ":bug:": "☣",
    ":lock:": "⚿",
    ":key:": "⚷",
    ":gear:": "⚙",
    ":package:": "■",
    ":chart_with_upwards_trend:": "▲",
    ":chart_with_downwards_trend:": "▼",
    ":mag:": "◆",
    ":link:": "⇒",
    ":clipboard:": "☑",
    ":pencil:": "✎",
    ":pencil2:": "✏",
    ":book:": "§",
    ":books:": "§§",
    ":hammer:": "⚒",
    ":wrench:": "⚙",
    ":shield:": "⚑",
    ":zap:": "⚡",
    ":thumbsup:": "✔",
    ":thumbsdown:": "✘",
    ":100:": "‼",
    ":boom:": "⚡",
    ":point_right:": "▶",
    ":point_left:": "◀",
    ":information_source:": "ℹ",
    ":exclamation:": "‼",
    ":question:": "‽",
    ":+1:": "✔",
    ":-1:": "✘",
    ":green_circle:": "●",
    ":red_circle:": "●",
    ":yellow_circle:": "●",
    ":blue_circle:": "●",
}


ALERT_THEMES = {
    # ── GFM Standard ──────────────────────────────────────────────
    "note": {
        "icon": "ℹ",
        "label": "Note",  # U+2139
        "bar": (59, 130, 246),
        "bg": (239, 246, 255),
        "title": (30, 80, 180),
    },
    "tip": {
        "icon": "☀",
        "label": "Astuce",  # U+2600
        "bar": (34, 197, 94),
        "bg": (240, 253, 244),
        "title": (20, 120, 50),
    },
    "important": {
        "icon": "‼",
        "label": "Important",  # U+203C
        "bar": (168, 85, 247),
        "bg": (250, 240, 255),
        "title": (100, 40, 180),
    },
    "warning": {
        "icon": "⚠",
        "label": "Attention",  # U+26A0
        "bar": (234, 179, 8),
        "bg": (255, 251, 235),
        "title": (150, 100, 0),
    },
    "caution": {
        "icon": "☠",
        "label": "Danger",  # U+2620
        "bar": (239, 68, 68),
        "bg": (254, 242, 242),
        "title": (180, 20, 20),
    },
    # ── Custom Harness ──────────────────────────────────────
    "success": {
        "icon": "✔",
        "label": "Succès",  # U+2714
        "bar": (22, 163, 74),
        "bg": (236, 253, 245),
        "title": (15, 120, 50),
    },
    "error": {
        "icon": "✘",
        "label": "Erreur",  # U+2718
        "bar": (220, 38, 38),
        "bg": (254, 236, 236),
        "title": (180, 20, 20),
    },
    "info": {
        "icon": "ℹ",
        "label": "Information",  # U+2139
        "bar": (56, 189, 248),
        "bg": (240, 249, 255),
        "title": (10, 100, 180),
    },
    "question": {
        "icon": "‽",
        "label": "Question",  # U+203D
        "bar": (139, 92, 246),
        "bg": (245, 243, 255),
        "title": (90, 50, 200),
    },
    "todo": {
        "icon": "☐",
        "label": "À faire",  # U+2610
        "bar": (251, 146, 60),
        "bg": (255, 247, 237),
        "title": (160, 80, 0),
    },
    "done": {
        "icon": "☑",
        "label": "Terminé",  # U+2611
        "bar": (34, 197, 94),
        "bg": (236, 253, 245),
        "title": (15, 120, 50),
    },
    "bug": {
        "icon": "☣",
        "label": "Bug",  # U+2623
        "bar": (239, 68, 68),
        "bg": (255, 241, 242),
        "title": (170, 30, 30),
    },
    "fix": {
        "icon": "⚒",
        "label": "Correctif",  # U+2692
        "bar": (14, 165, 233),
        "bg": (240, 249, 255),
        "title": (10, 100, 170),
    },
    "performance": {
        "icon": "⚡",
        "label": "Performance",  # U+26A1
        "bar": (234, 179, 8),
        "bg": (254, 252, 232),
        "title": (140, 100, 0),
    },
    "security": {
        "icon": "⚑",
        "label": "Sécurité",  # U+2691
        "bar": (220, 38, 38),
        "bg": (254, 242, 242),
        "title": (160, 20, 20),
    },
    "deprecated": {
        "icon": "✗",
        "label": "Déprécié",  # U+2717
        "bar": (156, 163, 175),
        "bg": (243, 244, 246),
        "title": (90, 90, 100),
    },
    "example": {
        "icon": "§",
        "label": "Exemple",  # U+00A7
        "bar": (99, 102, 241),
        "bg": (238, 242, 255),
        "title": (60, 60, 180),
    },
    "prerequisite": {
        "icon": "☑",
        "label": "Prérequis",  # U+2611
        "bar": (168, 85, 247),
        "bg": (250, 240, 255),
        "title": (100, 40, 180),
    },
    "reference": {
        "icon": "⇒",
        "label": "Référence",  # U+21D2
        "bar": (71, 85, 105),
        "bg": (241, 245, 249),
        "title": (50, 60, 80),
    },
    "data": {
        "icon": "▲",
        "label": "Données",  # U+25B2
        "bar": (14, 165, 233),
        "bg": (236, 248, 255),
        "title": (10, 90, 160),
    },
    "sql": {
        "icon": "◆",
        "label": "SQL",  # U+25C6
        "bar": (30, 41, 59),
        "bg": (241, 245, 249),
        "title": (30, 40, 60),
    },
    "config": {
        "icon": "⚙",
        "label": "Configuration",  # U+2699
        "bar": (107, 114, 128),
        "bg": (243, 244, 246),
        "title": (70, 75, 85),
    },
    "insight": {
        "icon": "★",
        "label": "Constat",  # U+2605
        "bar": (245, 158, 11),
        "bg": (255, 251, 235),
        "title": (150, 90, 0),
    },
    "decision": {
        "icon": "⚖",
        "label": "Décision",  # U+2696
        "bar": (99, 102, 241),
        "bg": (238, 242, 255),
        "title": (55, 55, 170),
    },
    "recommendation": {
        "icon": "▶",
        "label": "Recommandation",  # U+25B6
        "bar": (16, 185, 129),
        "bg": (236, 253, 245),
        "title": (10, 110, 70),
    },
}
