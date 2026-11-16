"""Fleet usage reporting from operator-selected exports and persisted rates."""

from __future__ import annotations

TITRE_LEGENDE = "Comment lire ces chiffres"
LEGENDES: dict[str, tuple[tuple[str, str], ...]] = {
    "s1-indicateurs": (
        (
            "Dépense cumulée sur la période",
            "Somme des coûts recalculés à partir des tokens, modèle par modèle, avec la grille tarifaire du référentiel. Le chiffrage du collecteur n'est repris que pour les modèles absents de cette grille, jamais compté à zéro.",
        ),
        (
            "Rythme actuel",
            "Dépense des 30 derniers jours de la collecte, ramenée à un mois. La fenêtre s'ancre sur le dernier jour où de l'activité a été mesurée, pas sur la date d'exécution du rapport : deux éditions d'une même collecte donnent le même chiffre.",
        ),
        (
            "Comptes actifs",
            "Nombre de comptes portant au moins une ligne de dépense sur la période. Le compartiment `poste-hote` en est exclu : il porte de la dépense réelle, mais ce n'est pas un compte.",
        ),
        (
            "Sessions",
            "Sessions distinctes relevées par le collecteur, identifiées par leur identifiant de session. Une session à cheval sur deux journées n'est comptée qu'une fois.",
        ),
        (
            "Appels API",
            "Nombre de requêtes envoyées aux modèles, additionné depuis le résumé de chaque compte. Un seul tour de conversation en déclenche souvent plusieurs — un appel n'est pas une question posée par un humain.",
        ),
        (
            "Volume traité",
            "Total des tokens portés par la collecte : entrée, sortie, lecture de cache et écriture de cache confondues. C'est un volume, pas une assiette de facturation — son tarif dépend du modèle et du registre configuré.",
        ),
        (
            "Coût moyen par session",
            "Dépense cumulée divisée par le nombre de sessions. La distribution étant très asymétrique, cette moyenne dépasse largement la session médiane : la section 6 donne les deux.",
        ),
        (
            "Coût moyen par appel API",
            "Dépense cumulée divisée par le nombre d'appels. Il dépend surtout du modèle employé et de la part du contexte servie par le cache, très peu de la longueur de la question.",
        ),
    ),
    "s2-trajectoire": (
        (
            "Mois",
            "Mois calendaire des journées d'activité relevées. Un mois sans aucune activité ne figure pas dans le tableau — la trajectoire n'affiche que les mois porteurs.",
        ),
        (
            "Coût",
            "Réparti, non mesuré : le total revalorisé de chaque compte est ventilé sur ses journées au prorata des tokens que le détail quotidien lui attribue. Le collecteur n'indique pas quel modèle a été employé jour par jour.",
        ),
        (
            "Part",
            "Part du mois dans la dépense cumulée de la fenêtre mesurée. Les parts peuvent ne pas totaliser exactement 100 % : une fraction de la dépense n'est pas datable faute d'être rapportée jour par jour.",
        ),
        (
            "Variation",
            "Rapport entre le coût du mois et celui du mois précédent. Elle n'est calculée qu'entre deux mois entiers qui se suivent au calendrier, et seulement si le mois de référence pèse au moins 1 % du cumul : en deçà, un facteur mesure la petitesse de son dénominateur.",
        ),
        (
            "Sessions",
            "Sessions distinctes dont la date de début tombe dans le mois. Additionner les sessions quotidiennes en donnerait davantage, puisque chaque session franchissant minuit y compterait deux fois.",
        ),
        (
            "Appels et Tokens",
            "Mesurés, repris tels quels du détail quotidien du collecteur. Ce sont les seules colonnes du tableau qui ne doivent rien à une répartition.",
        ),
        (
            "(partiel)",
            "Mois dont la fenêtre mesurée ne couvre pas tous les jours, au début ou à la fin. Son montant n'est pas comparable à celui d'un mois plein, et aucune variation n'est calculée à partir de lui ni pour lui.",
        ),
    ),
    "s3-activite": (
        (
            "Poste",
            "Nature du travail, telle que le collecteur classe chaque tour de conversation. La classification est la sienne : le rapport la reprend, il ne la recalcule pas et ne peut pas l'arbitrer.",
        ),
        (
            "Dépense",
            "Répartie, non mesurée : le total revalorisé de chaque compte est ventilé entre ses postes au prorata du coût que le collecteur y relève — à défaut, au prorata des tours. Elle situe un poste dans l'ensemble, elle ne refacture pas.",
        ),
        ("Part", "Part du poste dans la dépense de la période, sur le même périmètre que la section 1."),
        (
            "Tours",
            "Nombre d'échanges classés dans ce poste. Un tour peut déclencher plusieurs appels API : un poste à faible nombre de tours et forte dépense est un travail long, pas un travail fréquent.",
        ),
        (
            "Comptes",
            "Nombre de comptes distincts ayant de l'activité sur ce poste. Il distingue un usage répandu d'une dépense portée par une seule personne.",
        ),
    ),
    "s4-bascule": (
        (
            "Harnais",
            "Le serveur MCP Data Explorer, point d'accès unique aux données : index sémantique bilingue, profilage, catalogue de jointures, annotations métier, lignage ETL. Les noms d'outils canoniques et les noms historiques reconnus sont regroupés.",
        ),
        (
            "Accès direct",
            "Les appels directs aux sources reconnus dans les transcripts importés, en dehors du MCP Data Explorer. Ce comptage ne décrit pas les permissions actuelles du produit.",
        ),
        (
            "Taux de bascule",
            "Appels harnais divisés par la somme des deux chemins d'accès au datalake. Les appels d'outils qui ne touchent pas au datalake — lecture de fichier, exécution de commande — n'entrent pas au dénominateur : ce taux mesure un choix de chemin, pas une part d'activité.",
        ),
        (
            "Source",
            "Les transcripts d'exécution de tous les comptes, dont on n'extrait que les **noms d'outils appelés** : ni requêtes, ni contenus de messages, ni résultats. Le collecteur, lui, ne rapporte aucun appel MCP — cette section est la seule du rapport à ne pas venir de lui.",
        ),
    ),
    "s4-comptes": (
        (
            "Bascule",
            "Part des accès au datalake de ce compte passant par le harnais. Elle n'est pas calculée en deçà de 10 accès : sous ce seuil, le taux décrit un hasard plutôt qu'une pratique.",
        ),
        (
            "Outils distincts",
            "Nombre d'outils différents du harnais que le compte a réellement appelés. Il mesure l'étendue exploitée, pas le volume : un compte peut faire beaucoup d'appels sur trois outils.",
        ),
        (
            "Workflow conforme",
            "Part des sessions ayant exécuté du SQL (`execute_sql`, `execute_sql_batch`) où un cadrage (`search_columns`) puis un profilage (`profile_table`, `describe_schema`) ont précédé la **première** requête, selon la séquence mesurée. Une session qui n'a jamais écrit de SQL n'entre pas au dénominateur, et l'ordre compte : un profilage lancé après coup ne rattrape pas une requête écrite à l'aveugle.",
        ),
        (
            "Capitalisation",
            "Nombre d'appels qui laissent une trace durable dans le patrimoine partagé : `km_add` pour une jointure validée au catalogue, `doc_add` et `doc_confirm` pour une annotation métier, `quality_set_threshold` et `quality_set_spof` pour le registre qualité. C'est ce qui reste d'une session une fois qu'elle est close, et dont la session suivante hérite sans le redécouvrir.",
        ),
    ),
    "s4-familles": (
        (
            "Recherche et cadrage",
            "L'index sémantique : `search_columns`, `search_columns_batch`, `find_columns`, `find_join_columns`, `column_index_stats`. C'est l'entrée normale d'une analyse — trouver la bonne colonne avant d'écrire la moindre requête.",
        ),
        (
            "Profilage",
            "`profile_table`, `describe_schema`, `profile_column`, `smart_sample`, `value_distribution` : ce qui décrit une table — types, nullité, historisation SCD2, documentation, jointures connues — avant qu'on la requête.",
        ),
        (
            "Requêtage SQL",
            "`execute_sql` et `execute_sql_batch`, le SQL libre. Dernier recours dans le workflow prescrit : une part écrasante sur ce poste signale un usage qui contourne les outils spécialisés.",
        ),
        (
            "Qualité",
            "Audits de fraîcheur, de nullité, de doublons, d'orphelins, de cardinalité et de cohérence SCD2, plus les scores et seuils du registre qualité.",
        ),
        (
            "Catalogue de jointures",
            "Le KM : consultation d'une jointure connue, recherche de chemin entre deux tables, validation, inscription et contrôle de santé. Une jointure non inscrite est une jointure perdue.",
        ),
        (
            "Annotations métier",
            "Le savoir métier attaché aux objets de la base — pièges, règles, dépréciations, glossaire — consulté, cherché, ajouté ou confirmé. C'est le canal unique de mémoire du harnais.",
        ),
        (
            "Lignage ETL",
            "Lecture des transformations ETL : d'où vient une donnée, quel SQL construit une colonne, ce que sa modification casserait en aval.",
        ),
        (
            "Coût et consommation",
            "Les outils `usage_*` et `cost_*`, qui mesurent ce que coûte le harnais lui-même et tiennent la grille tarifaire. Ce rapport en est le produit.",
        ),
        (
            "Infrastructure",
            "Diagnostic PostgreSQL — recovery, réplication, conflits — et gate d'accès aux bases de préproduction.",
        ),
    ),
    "s5-comptes": (
        (
            "Compte",
            "Identifiant du compte utilisateur sous lequel l'agent s'est exécuté. `poste-hote` n'en est pas un : c'est le poste sous lequel tourne la plateforme, et son activité n'est imputable à personne.",
        ),
        (
            "Dépense",
            "Mesurée, pas répartie : coût recalculé à la grille du référentiel à partir des tokens du compte, modèle par modèle. C'est la colonne la plus solide du rapport, et celle dont toutes les répartitions partent.",
        ),
        (
            "Cumul",
            "Somme des parts jusqu'à cette ligne incluse, comptes triés du plus lourd au plus léger. Elle situe le compte dans la concentration de la dépense : la ligne où le cumul franchit 80 % dit combien de comptes font le budget.",
        ),
        (
            "$/session",
            "Dépense du compte divisée par son nombre de sessions. Un montant élevé signale des sessions longues, pas nécessairement un usage excessif — la section 6 en donne la distribution.",
        ),
        (
            "Appels et Tokens",
            "Mesurés, repris du résumé et du détail par modèle du collecteur. Ce sont les grandeurs sur lesquelles la revalorisation s'appuie.",
        ),
    ),
    "s6-distribution": (
        (
            "Coût réparti",
            "Aucune session n'est chiffrée directement : le collecteur ne dit pas quel modèle elle a employé. Le total revalorisé de chaque compte est donc ventilé sur ses sessions au prorata de leurs appels API. La forme de la distribution est fiable, le montant exact d'une session donnée ne l'est pas.",
        ),
        (
            "Coût médian d'une session",
            "La session du milieu : la moitié des sessions coûte moins, la moitié coûte plus. Insensible aux sessions extrêmes, contrairement à la moyenne — l'écart entre les deux mesure l'asymétrie.",
        ),
        (
            "9ᵉ décile",
            "Seuil au-dessus duquel se trouvent les 10 % de sessions les plus coûteuses. En deçà de dix sessions, le maximum est retenu faute de décile calculable.",
        ),
        (
            "Part des sessions les plus lourdes",
            "Part de la dépense totale concentrée dans les 10, puis les 25 sessions les plus coûteuses. C'est l'indicateur qui décide où porter l'examen : une consigne générale de sobriété ne touche pas ce qui fait le budget.",
        ),
        (
            "Tours",
            "Nombre d'échanges de la session. Rapporté aux appels, il distingue une session longue d'une session qui a beaucoup appelé sur peu de questions.",
        ),
    ),
    "s7-modeles": (
        (
            "Modèle",
            "Identifiant du modèle tel que la grille du référentiel le nomme. Les libellés du collecteur y sont ramenés par une table d'alias, ce qui évite qu'un même modèle compte deux fois sous deux orthographes.",
        ),
        (
            "Appels",
            "Appels attribués à ce modèle. Deux régimes, selon ce que porte la collecte : mesurés quand le détail par modèle donne le nombre d'appels, reconstitués au prorata des tokens quand il ne le donne pas. L'annexe dit lequel des deux s'applique, et chiffre l'écart avec le résumé par compte plutôt que de le combler.",
        ),
        (
            "$/Mtok",
            "Coût **observé** au million de tokens : dépense du modèle divisée par son volume total. Il intègre le mix réel entre entrée, sortie et cache, et n'est donc pas le tarif catalogue — un modèle bien mis en cache peut y paraître moins cher qu'un modèle nominalement moins cher.",
        ),
        (
            "Comptes",
            "Nombre de comptes distincts ayant employé ce modèle. Un modèle coûteux employé par un seul compte relève d'un arbitrage individuel, pas d'une politique de flotte.",
        ),
    ),
    "s7-cache": (
        (
            "Tokens servis depuis le cache",
            "Contexte relu d'un appel à l'autre sans être refacturé plein tarif : la lecture de cache coûte le dixième du tarif d'entrée.",
        ),
        (
            "Tokens d'entrée facturés plein tarif",
            "Contexte présenté au modèle sans avoir pu être servi depuis le cache. C'est le poste que la réutilisation du contexte fait baisser.",
        ),
        (
            "Tokens d'écriture de cache",
            "Mise en cache d'un contexte pour les appels suivants. Elle coûte plus cher qu'une entrée simple — ×1,25 en rétention 5 minutes, ×2 en rétention 1 heure. Le collecteur ne distingue pas les deux : le tarif le moins cher est appliqué, donc le coût affiché est un plancher.",
        ),
        (
            "Part du volume servie par le cache",
            "Lectures de cache rapportées à l'ensemble du contexte présenté en entrée : lectures, entrées plein tarif et écritures de cache. Les tokens de sortie n'entrent pas dans ce rapport.",
        ),
        (
            "Économie réalisée",
            "Différence, calculée modèle par modèle, entre ce que les tokens lus en cache auraient coûté au tarif d'entrée et ce qu'ils ont coûté au tarif de lecture. C'est un acquis de conduite des sessions, pas un effet de tarif : il se perd si les contextes cessent d'être réutilisés.",
        ),
    ),
    "s8-leviers": (
        (
            "Enjeu",
            "Ordre de grandeur de ce que le levier met en jeu, adossé à un chiffre du rapport. Ce n'est ni une économie engagée ni un objectif : c'est de quoi hiérarchiser les gestes entre eux.",
        ),
        (
            "Fondement",
            "La mesure du rapport dont le levier découle, avec la section qui la porte. Un levier sans fondement chiffré n'a pas sa place ici.",
        ),
    ),
}


def termes(cle: str) -> tuple[tuple[str, str], ...]:
    """Les couples ``(terme, définition)`` d'un bloc, ou rien s'il n'existe pas.

    Retourner un tuple vide plutôt que lever : une légende absente doit
    dégrader le rendu d'un bloc, jamais faire échouer la production du
    rapport.
    """
    return LEGENDES.get(cle, ())


def markdown(cle: str) -> list[str]:
    """Le bloc de légende en markdown — jumeau exact du rendu HTML.

    Rendu en puces ``- **Terme** — définition.`` : le contrôle de concordance
    de prose compare phrase à phrase, et une puce du markdown se retrouve
    telle quelle dans le ``<li>`` du dashboard.
    """
    entrees = termes(cle)
    if not entrees:
        return []
    lignes = ["", f"*{TITRE_LEGENDE}.*", ""]
    lignes += [f"- **{terme}** — {definition}" for terme, definition in entrees]
    return lignes


def payload() -> dict[str, list[list[str]]]:
    """Les légendes prêtes à être embarquées dans le dashboard.

    Le JSON ne connaît pas le tuple : les couples deviennent des listes de
    deux chaînes. Le JavaScript n'a rien à composer — il rend ce qu'il reçoit,
    ce qui garantit que les deux documents disent la même phrase.
    """
    return {cle: [[t, d] for t, d in entrees] for cle, entrees in LEGENDES.items()}
