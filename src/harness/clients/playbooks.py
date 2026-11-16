"""Portable versions of the retained command and workflow instructions.

These are opt-in procedures, not prerequisites for ordinary data questions.
Names retain the original user entrypoints; deployment-specific conventions do
not. Every source operation still goes through the one configured business MCP.
"""
from .empirical import METHODOLOGY

COMMON = METHODOLOGY + '\n' + """Applique les instructions du workspace et les capacités réellement annoncées
par le MCP `harness`. Aucune lecture d'un autre skill n'est nécessaire. Les sources,
modèles et environnements viennent de la configuration observée, jamais d'une
convention supposée. Réutilise les identifiants d'exécution uniquement en interne.
Privilégie les noms métier historiques lorsqu'ils sont annoncés ; dans une
installation autonome, utilise seulement les alternatives renvoyées par la
découverte, sans chercher plusieurs outils pour la même opération.
La restitution métier cite les sources et objets lisibles, les constats et les
limites ; elle n'affiche pas les identifiants techniques de preuve.

Une erreur, une mesure absente, une couverture partielle ou une observation ancienne
reste explicite. Une relation déclarée ne prouve pas sa validité mesurée. Utilise
les appels spécialisés et regroupe les lectures indépendantes. Les mutations
restent soumises aux permissions et à l'idempotence du runtime.

Après l'analyse, examine les découvertes métier durables, consulte les annotations
existantes et propose une formulation concrète à valider si elle apporte quelque
chose. N'enregistre rien sans l'accord applicable de l'utilisateur. Un volume
ponctuel ou un détail technique seul ne justifie pas une annotation. En l'absence
d'apport pertinent, omets la rubrique. Pour une proposition utile, applique le
bandeau « 💾 ANNOTATION MÉTIER — À VALIDER » et les six catégories fixes de
PERSONALITY.md, inclus dans les instructions du workspace. Ce rappel ne passe
jamais par un blocage de fin de conversation. Les connaissances partagées vont dans
la KM ; un rapport explicitement demandé est un livrable, pas une mémoire parallèle.
Une annotation équivalente peut être proposée pour confirmation si les observations
l'étayent. Une correction ou suppression de note obsolète nécessite elle aussi un
accord explicite ; un refus ou une absence de découverte pertinente clôt ce point.
Centralise les écritures de connaissance dans l'agent principal. Les sous-agents
remontent leurs candidats, sources, portées et limites sans écrire pour multiplier
les confirmations d'une même observation.
"""

PLAYBOOKS = {
    'data-analysis': (
        'Sur demande explicite de la procédure data-analysis ou de ses parcours outillés ; '
        'les questions de données ordinaires utilisent directement les instructions du workspace.',
        """Résous les concepts par search_columns et doc_search, puis examine schéma,
annotations et jointures existantes. Pour le détail d'une table dans un grand
schéma, utilise describe_schema avec table si cet argument est annoncé.
Choisis entre lecture de métadonnées et mesure
selon la question. Pour les mesures, réutilise les observations encore applicables
ou choisis les contrôles discriminants nécessaires ; vérifie clés,
grain, versions, filtres et population avant de calculer. Préfère audit_table,
validate_join ou les outils batch quand leurs contrôles correspondent au besoin.
Une jointure nouvelle doit être mesurée avant d'être présentée comme fiable ; sa
capitalisation conserve la provenance et nécessite le contrôle de santé adapté.
L'évaluation finale porte sur les appels de la demande courante, avec ses limites.
"""),
    'data-analyst': (
        'Sur demande explicite du parcours data-analyst ; ne pas charger pour chaque question métier.',
        """Cadre la question, la population, la période, le grain attendu et les unités.
Cherche le catalogue et la documentation ensemble, puis vérifie les objets et leurs
colonnes. Consulte les jointures et avertissements utiles. N'assimile pas une ligne
à une entité métier ni une absence de mesure à zéro. Vérifie les filtres de versions
et de suppression selon le schéma réellement observé. Estime le volume avant un
échantillon ou un export. Un échantillon n'est pas une mesure exhaustive.
Restitue faits mesurés, interprétations, limites et prochaine décision utile.
Un avertissement ou une dépréciation impose de revoir la conclusion ou d'expliquer
pourquoi il n'est pas applicable. La fin comprend l'examen de capitalisation métier.
"""),
    'deep-analysis': (
        'Pour une demande explicite d’analyse approfondie ou de rapport d’investigation itératif.',
        """Cadre le périmètre et les questions à résoudre. Procède par étapes : hypothèse,
contrôle choisi, observation, interprétation et question restante. Délègue une revue
indépendante des conclusions lorsque plusieurs hypothèses ou mesures se combinent.
Si un rapport est demandé, écris un livrable dans un emplacement autorisé ; préserve
un document existant et ajoute les nouvelles étapes sans réécrire les observations
antérieures. Une correction cite l'étape invalidée. Conserve la requête exacte dans
l'annexe technique seulement si elle est demandée ; le corps reste compréhensible
par son destinataire. Termine par faits, recommandations, réserves et pistes utiles.
Le PDF est produit sur demande explicite avec le convertisseur installé :
`python -I -m harness.reporting.pdf_cli --input RAPPORT.md --title "Titre du rapport" --output RAPPORT.pdf`.
Utilise l'interpréteur où le paquet de Data Explorer est installé. Ne remplace pas un
rapport existant sans autorisation ; choisis un autre nom si nécessaire.
Vérifie le fichier produit et le rendu ; une commande réussie ne prouve pas sa
lisibilité. Si le convertisseur n'est pas disponible sur l'hôte, signale cette limite.
"""),
    'recette': (
        'Pour une demande explicite de recette, validation fonctionnelle ou vérification d’un développement.',
        """Lis la demande et les observations autorisées. Identifie objets modifiés,
environnement cible, critères d'acceptation et hypothèses. Construis un plan reliant
chaque critère à un contrôle exécutable et au résultat attendu. Utilise le périmètre
déjà autorisé ; clarifie les critères ou actions réellement manquants avant d'en
dépendre. Une gate de préproduction ne vaut pas permission d'écriture en source.
Exécute les tests indépendants en parallèle. Pour chaque critère, conserve attendu,
observé et verdict : satisfait, échoué, non testé ou non mesurable. Une vérification
de schéma ou de lignage peut être fondée sur des métadonnées sans requête SQL.
Un contrôle bloquant non exécuté empêche de conclure à une recette complète.
Pour une anomalie complexe, approfondis puis reviens au plan. Restitue le verdict
global et chaque réserve. Si tu as activé une gate pour cette recette, referme-la
en fin de travail. Prépare les candidats KM après consultation des notes existantes,
avec contenu, portée et preuves ; applique le circuit de décision courant du produit.
Une recette échouée ou partiellement exécutée ne valide pas une nouvelle règle
métier : conserve les anomalies et hypothèses comme telles, sans confirmation KM
automatique. Respecte la validation du plan déjà donnée et demande seulement les
critères ou autorisations encore nécessaires.
"""),
    'strategy-cost-report': (
        'Pour une demande explicite de rapport de consommation, de coûts ou d’adoption à l’échelle d’une équipe.',
        """Identifie la période, le périmètre de comptes, le fuseau, les collecteurs et
leurs dernières observations. Vérifie séparément la disponibilité des consommations,
des tarifs et des traces d'usage de Data Explorer. Les compteurs de tokens, montants
facturés, estimations tarifaires et coûts manquants ne sont pas interchangeables.
Un rapport individuel ne représente pas une flotte. Un collecteur absent pour un
client ne démontre pas une consommation nulle. Ne déduis pas l'adoption d'un coût :
elle exige les appels observés, leur période et leur population.
Pour le périmètre individuel, usage_session_cost, usage_report, usage_top_sessions,
cost_lookup et cost_rse_report sont utilisables seulement s'ils sont annoncés.
Pour une flotte, exige une source agrégée explicitement autorisée ; ne parcours pas
les répertoires d'autres comptes et ne collecte pas leurs conversations. Sans cette
source, livre le diagnostic de couverture, pas un rapport prétendument exhaustif.
Réconcilie totaux, sous-totaux, unités et dénominateurs ; documente doublons et données
exclues. Sépare totaux observés et estimés. N'invente aucun tarif ni conversion carbone.
Les métriques d'usage peuvent compter les outils et les séquences sans exposer le
contenu des messages ou résultats. Restitue couverture, tendance comparable et
limites. Génère un livrable seulement si demandé et si ses sources sont disponibles.
"""),
    'update-functionals': (
        'Pour une demande explicite de rédaction ou de mise à jour d’une documentation fonctionnelle.',
        """Identifie le composant, les publics et les documents autorisés. Relie chaque
fonction décrite à un comportement observable, ses entrées, résultats, échecs et
limites. Sépare fonctionnement constaté, contrat annoncé et fonctionnalités projetées.
Rédige intention, périmètre, parcours, règles, dépendances et limites avec le
vocabulaire du lecteur. Ne transforme pas une liste de fonctions en explication
métier et n'invente pas un fonctionnement à partir du seul nom d'un module.
Préserve les textes utilisateur et sections hors périmètre. Mets à jour uniquement
ce que le changement justifie ; signale une dérive narrative que les faits générés
ne peuvent vérifier. Confronte exemples et contrats à des preuves ou tests adaptés.
Ne modifie pas manuellement les sections de référence générées. Si le projet possède
un générateur de faits ou un contrôle de dérive documentaire, régénère puis exécute
le contrôle déclaré. Sans outillage applicable, distingue la revue manuelle de cette
validation mécanique ; n'annonce pas un test exécuté sur la seule présence du script.
Pour l'architecture, explique les responsabilités et échanges, puis un diagramme
si utile. Le PDF est optionnel, généré et contrôlé comme un livrable séparé.
"""),
    'update-technicals': (
        'Pour une demande explicite de rédaction ou de mise à jour d’une documentation technique.',
        """Pars du diff ou du périmètre déclaré, puis inspecte le code effectivement
accessible. Relie les changements à leurs sections documentaires : contrats,
configuration, dépendances, persistance, erreurs, limites et tests. Vérifie les
appels entre modules ; ne déduis pas l'activation d'un composant de sa présence.
Conserve les descriptions non concernées. Documente les nouvelles obligations
de configuration et les migrations, puis vérifie les exemples exécutables et les
commandes annoncées. Les faits générés ne valident pas automatiquement la narration.
Préserve les blocs générés et passe par leur générateur déclaré. Exécute les contrôles
de dérive documentaire configurés pour les modules modifiés, s'ils sont disponibles.
N'utilise un extracteur spécifique à un langage que s'il correspond au projet.
Actualise la date et les annexes concernées, puis contrôle les liens et le rendu
du livrable. Un PDF est généré uniquement s'il fait partie de la demande.
"""),
    'ai-audit': (
        'Pour la commande ai-audit ou une demande explicite d’audit qualité d’un périmètre de données.',
        """Résous le périmètre à partir du schéma, des tables ou des concepts demandés.
Consulte documentation et jointures, puis établis les contrôles adaptés aux clés,
montants, dates et colonnes critiques réellement présentes. Les seuils proviennent
d'une configuration explicite ; leur absence reste non mesurée. Le tableau initial
sert à prioriser les investigations, sans inventer de score global.
Approfondis les anomalies, les objets critiques et ceux dont la couverture empêche
une conclusion. Pour chaque score disponible, indique couverture et dimensions
mesurées, non mesurées ou réellement sans objet. Vérifie la santé des jointures
concernées si cela est autorisé ; une santé ancienne ne devient pas une mesure live.
Restitue les anomalies, contrôles manquants, effets métier possibles et propositions
de correction. La capitalisation distingue règles métier et relations techniques.
Si des seuils manquent, propose des valeurs justifiées au métier ; ne les applique
via quality_set_threshold que si l'outil est annoncé et l'utilisateur a donné son
accord. Une valeur arbitraire ne remplace pas un SLA absent.
"""),
    'ai-lineage': (
        'Pour la commande ai-lineage ou une demande explicite de traçage, d’impact ou d’exploration des flux.',
        """Résous l'objet exact, puis choisis le mode : dépendances amont/aval, impact,
colonne ou domaine. Le graphe conserve les objets et relations observés. Vérifie
les transformations par inspection des opérations et du SQL disponible lorsque
cela peut confirmer ou contredire le chemin présenté. Résous les références de
provenance compactées et signale les bornes, conflits, zones absentes et dates.
Une recherche textuelle de colonne dans du SQL ne constitue pas son lignage prouvé.
Un graphe complet dans sa fenêtre ne certifie pas l'exhaustivité du système source.
Distingue jointures, dépendances et causalité. Présente un diagramme lisible si
utile, avec transformations clés et limites. Le SQL exact est réservé au besoin
technique exprimé ; l'explication métier décrit l'effet des transformations.
"""),
    'ai-map': (
        'Pour la commande ai-map ou une demande explicite de cartographie d’un domaine métier.',
        """Résous les concepts par recherche de colonnes et de documentation, puis
identifie les objets de chaque couche réellement déclarée. Ne suppose aucun nom
ni rôle de couche. Examine les schémas, annotations et jointures pertinentes.
Les volumes ou fraîcheurs nécessitent une mesure autorisée ; la cartographie peut
rester entièrement fondée sur les métadonnées si c'est la demande.
Construis un diagramme avec noms lisibles et légende distinguant relations
déclarées, jointures mesurées et dépendances. Ne représente pas une simple
similitude de nom comme un lien établi. Restitue les tables par fonction,
les connaissances actives, la couverture et les zones restant à vérifier.
Le rapport est dans la réponse sauf demande de fichier. Termine par les
observations métier pertinentes proposées à la capitalisation, après déduplication.
"""),
}


def profile_files(client):
    providers = ('codex', 'claude') if client == 'both' else (client,)
    files = {}
    for provider in providers:
        directory = '.agents' if provider == 'codex' else '.claude'
        for name, (description, procedure) in PLAYBOOKS.items():
            text = f'---\nname: {name}\ndescription: {description}\n---\n\n{COMMON}\n{procedure}'
            files[f'{directory}/skills/{name}/SKILL.md'] = ('full', text)
    return files
