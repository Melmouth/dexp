# Recette avant ouverture client

[Documentation](../README.md) · [Déploiement](DEPLOY.md) · [Exploitation](OPERATIONS.md) · [Architecture](../ARCHITECTURE/README.md)

Consigner pour chaque contrôle : version, plateforme, périmètre, action, attendu,
observé et verdict. Conserver les preuves dans un emplacement de recette privé,
sans secret ni copie inutile de données métier. Un contrôle non exécuté reste
non exécuté ; un échec ou une limite ne devient pas un succès par reformulation.

## 1. Contrôles locaux sans accès client

Vérifier les contrats de diffusion et de réexamen avec les cinq comptes de démo
et deux espaces isolés, sur SQLite puis PostgreSQL avec rôle applicatif non
propriétaire et RLS :

- [ ] Refuser une certification sans audience ; accepter une audience de
  consultation avec exploitation vide. Modifier l’audience et certifier dans
  la même transaction ; refuser une version périmée sans changement partiel.
- [ ] Rejouer les commandes anciennes et nouvelles sans seconde publication.
  Après modification d’audience ou retrait de certification, l’HTTP doit afficher
  l’état actuel sans modifier le reçu historique. Retirer les droits entre lecture
  et validation : aucun effet ne doit passer.
- [ ] Lire une conversation partagée en tant que Viewer autorisé, avant et après
  usage du KM. Exiger les droits supplémentaires pour contribuer. Révoquer une
  source : historique, pièces jointes et export doivent suivre la révocation.
- [ ] Rafraîchir la fiche pendant une saisie et changer d’espace pendant une
  requête : conserver les saisies locales, signaler le conflit, ne jamais afficher
  une réponse de l’ancien espace dans le nouveau.
- [ ] Révoquer la source d’une version historique alors que la tête reste accessible :
  retirer son contenu affiché et refuser sa réouverture depuis l’historique en cache.
- [ ] Réparer seulement les audiences vides des objets certifiés explicitement
  sélectionnés : aperçu sans mutation, panne de sauvegarde sans effet, conflit de
  version refusé. Interrompre après la première cible puis reprendre avec la même
  clé ; aucune double politique ni modification du modèle d’audience futur.
- [ ] Lancer une loupe sur une relation : contrôler la définition entière et
  sa version. Population vide, contrôle absent, rôle modifié ou ancienne tâche
  terminée ne doivent pas produire un résultat « contrôle réalisé ».
- [ ] Admettre la première découverte avec le catalogue gouverné complet sans
  compter les schémas de sortie dans l’entrée modèle. Refuser une observation de
  consommation étrangère/tardive et conserver les réservations en cours.
- [ ] Simuler un refus avant exécution puis un budget corrigé : une seule reprise
  durable, mêmes arguments et clé, aucun effet dupliqué après redémarrage. Afficher
  l’incident hors compteur d’appels ; conserver les messages intermédiaires.

Depuis le dépôt source :

```sh
make install
make check
```

Pour une cible de persistance PostgreSQL, lancer séparément et explicitement
`make product-state-check`. Cette commande démarre et détruit uniquement un cluster PostgreSQL
jetable de recette, avec rôles opérateur et applicatif distincts. Il ne démarre
aucune source existante et n’appelle aucun modèle payant. Le rapport JSON versionné
est écrit dans `dist/qualification/`. Le rapport du candidat indique les contrôles
réellement exécutés : topologie, concurrence, reprise, import et restauration.
Ne pas reprendre le nombre ou le verdict d'une ancienne version ; chaque saut
ou limite doit rester explicite.
Les flux natifs utilisent un SDK simulé dans cette recette.

Ces commandes couvrent les contrats et tests locaux. Les recettes nécessitant
une source distante ou un compte modèle doivent être lancées séparément, avec les
accès et l'accord applicables. Pour le frontend, la compilation et les tests
navigateur sont également nécessaires ; `make product-e2e` reconstruit les
artefacts et exécute la suite prévue pour le produit.

La suite locale couvre aussi la traduction de signal, sa relecture par un autre
connecteur, le lignage à branches multiples, les ambiguïtés, les propriétés
sensibles et les observations courantes sans publication de catalogue. La
comparaison du connecteur de flux avec l'implémentation historique utilise un
export et un serveur REST de test sur boucle locale ; aucune connexion client
n'est nécessaire. Le reçu de périmètre est conservé dans
`tests/test_nifi_parity.py` et `tests/parity/test_sql_etl.py`.

- [ ] Vérifier le manifeste et la provenance/signature du paquet à distribuer.
- [ ] Installer dans un préfixe neuf ; vérifier qu'aucun service source ou modèle
  n'a été démarré et qu'aucune KM d'un autre environnement n'a été copiée.
- [ ] Exécuter `harness-product doctor --config ...` ; toutes les erreurs de
  configuration doivent être résolues avant les tests réseau.
- [ ] Réinstaller le même paquet sans perte d'état, puis simuler un échec avant
  activation : l'environnement précédent doit rester sélectionné.
- [ ] Vérifier les versions, droits et fichiers gérés sur la plateforme cible ;
  un wrapper ou une compilation réussie ne vaut pas test de son exécution.

### Templates et installation sans PostgreSQL/dbt

- [ ] Dans un préfixe neuf, préparer les templates SQLite, snapshot et combiné
  depuis le CLI installé, sans `PYTHONPATH` du dépôt. Initialiser leurs catalogues
  avec accord opérateur sur des fixtures locales connues.
- [ ] Vérifier recherche et schéma, puis une mesure SQLite exacte. Le template
  de métadonnées refuse les mesures SQL ; aucun repli implicite ne le remplace.
- [ ] Comparer les empreintes des sources avant/après. Aucun fichier source n'a
  changé et aucune base/aucun ETL n'a démarré.
- [ ] Exécuter `tools/qualify_product_installation.py --archive PAQUET --offline
  --qualification --output RAPPORT` pour un paquet d'ingénierie. Vérifier le bloc
  `installed_connectors` ; retirer `--qualification` et fournir la clé éditeur
  pour le paquet signé. Les recettes PostgreSQL sont une option distincte.
- [ ] Avec une extension backend, créer puis rouvrir un espace, migrer, collecter,
  sauvegarder et relire. Tester sa factory en processus neuf ; une factory absente
  ou incomplète échoue avant publication et conserve le catalogue précédent.

## 2. Accès et séparation des espaces

- [ ] Tester le mode déclaré : login/mot de passe en local, IdP réel en OIDC ;
  vérifier déconnexion, expiration et révocation. Un mode ne contourne pas l'autre.
- [ ] En local, tester login incorrect, changement de mot de passe, renommage,
  suspension/réactivation et récupération administrateur hors HTTP. Les anciennes
  sessions sont refusées après les changements qui les invalident.
- [ ] Vérifier qu'un admin d'espace ne peut pas modifier les credentials globaux
  d'un autre compte ; le dernier administrateur d'identités reste accessible.
- [ ] Sur une restauration isolée, tester local → OIDC → local avec mappings
  explicites ; mêmes `user_id`, conversations, KM et comptes modèles. Refuser
  un mapping ambigu, un mode non admis ou une bascule sans administrateur accessible.
- [ ] Dans la démo seulement, tester les cinq comptes et leurs profils, puis un
  redémarrage, une réinstallation et un reset conversations/KM : login, mot de
  passe modifié, suspension et droits modifiés restent conservés.
- [ ] Tester deux comptes et deux espaces : aucune conversation, connaissance,
  preuve ou connexion native ne traverse leur périmètre autorisé.
- [ ] Tester les profils Admin, User, Viewer et AI Steward, puis un profil
  personnalisé. Admin seul ne certifie pas ; steward sans source ne voit pas la
  fiche ; dernier administrateur protégé, affectation révoquée immédiatement.
- [ ] En mode partagé, vérifier rôle applicatif non propriétaire/non `BYPASSRLS`,
  RLS forcée, mêmes tenant et clé d’authentification sur les API, mêmes marqueurs
  de volumes sur les workers ; refuser un stockage vide d’une autre machine.
- [ ] Révoquer un membre pendant un appel, une approbation et un téléchargement :
  aucun résultat ou accord ne doit survivre à la révocation applicable.
- [ ] Vérifier TLS, certificats, origines autorisées et URI de retour. Depuis le
  réseau utilisateur, `/internal` et le port privé ne doivent pas être accessibles.
- [ ] Connecter chaque fournisseur retenu par son flux officiel. Vérifier compte,
  modèle et effort réellement appliqués, puis changement d'effort dans le même fil.
- [ ] Tester login, statut, annulation et déconnexion depuis deux API. Un compte
  ne doit pas servir simultanément à une authentification et à une analyse.
  Après perte d’hôte, vérifier la quarantaine et le nettoyage explicite.
- [ ] Pour une API, vérifier modèle et effort demandés, protocole et outils réellement
  appliqués ; tester la perte d’un worker et l’absence de second effet après reprise.
  Le parcours réel Luna/Responses et l’accès client nécessitent leur propre reçu.
- [ ] Vérifier qu’un fournisseur désactivé ou non qualifié reste indisponible,
  sans repli automatique vers une API ou un autre compte.
- [ ] Avec LiteLLM, rechercher par nom et identifiant les modèles déclarés ;
  vérifier les modèles inaccessibles, retirés et incompatibles. Distinguer la
  découverte gratuite du compte d'une inférence effectivement réussie.
- [ ] Changer modèle, effort et mode standard/pro selon les options admises,
  vérifier leur émission réelle, puis un second échange dans le même fil.
  Les alias de passerelle ne prouvent pas seuls le modèle servi en amont.
- [ ] Vérifier l'ordre messages intermédiaires / outils / réponse finale et les
  groupes d'appels ; une erreur contrôlée ne doit produire aucun repli implicite.
- [ ] Lors d'une mise à jour du catalogue API, vérifier que les conversations et
  connexions natives restent utilisables et conservent leurs réglages par défaut.

## 3. Sources, schémas et lignage

Ces contrôles contactent uniquement les sources explicitement autorisées.

- [ ] Initialiser le catalogue avec l'opérateur ; vérifier les noms de sources,
  schémas, tables, colonnes, vues et dates sur un échantillon connu du client.
- [ ] Rechercher un objet par nom et vocabulaire métier ; distinguer objet absent,
  index incomplet et absence de connexion.
- [ ] Vérifier les mappings métadonnées/SQL selon les connecteurs retenus, une transformation multi-entrées et un
  parcours amont/aval connu. Les opérations observées doivent être conservées.
- [ ] Afficher le Mermaid retourné ; vérifier rendu, légendes et cohérence après
  streaming et réouverture. Un grand graphe doit rester lisible en vues séparées.
- [ ] Tester une limite de profondeur ou de taille : les branches bornées et les
  limites doivent être signalées, sans prétention d'exhaustivité.
- [ ] Avec un connecteur de métadonnées seul, vérifier que le lignage fonctionne
  et que les mesures SQL sont explicitement indisponibles.
- [ ] Refuser une mauvaise identité de source ou un artefact incohérent. Une
  collecte échouée doit conserver le catalogue précédent avec une erreur visible.
- [ ] Activer une politique 300/900 secondes sur un worker de recette ; vérifier
  qu'une API seule et `catalog_refresh=0` ne collectent rien. Refuser un budget
  cadence + durée + polling supérieur à l'âge maximal. Aucun modèle, chat, ETL
  ou service source ne doit être démarré par la maintenance.
- [ ] Relire un contenu inchangé : garder génération et publication, avancer
  seulement le contrôle autoritaire réussi. Un ancien cache reste historique ;
  un head `current_delivery` déclaré courant peut confirmer une ancienne version
  toujours déployée, sans annoncer des données récemment chargées.
- [ ] Arrêter le poller d'un miroir : son reçu et le catalogue deviennent périmés,
  même si le worker relit encore les fichiers. Refuser SHA incorrect, reçu absent,
  date future et TTL excessif ; un nouveau head valide préserve les versions antérieures.
- [ ] Simuler fichier absent, versions d’artefact incompatibles (invocations pour dbt), collecte incomplète,
  délai et perte de worker : préserver catalogue et KM. Après commit incertain,
  reprendre par réconciliation du reçu, même si le producteur est indisponible.
- [ ] Vérifier statut HTTP sous deux comptes et espaces, sans conversation active :
  aucune horloge d'une source interdite ne fuit. Avec une politique changée,
  un contrôle expiré ou la maintenance coupée, la méthodologie ne dit pas `verified`.
- [ ] Pour un connecteur API, vérifier une modification d'état connue : la lecture
  courante la voit sans publier de catalogue. Refuser ensuite la lecture : aucun
  ancien résultat ne doit être présenté comme courant. Un export indique toujours
  un état enregistré. Vérifier dates, compteurs récursifs et branches non comprises.
- [ ] Sur le connecteur de flux retenu, comparer un cas multi-entrées, un SQL de
  construction, une cible dynamique résolue puis ambiguë et un service partagé.
  Vérifier certificat, authentification, périmètre des droits et version réelle
  de l'API ; des limites de collecte atteintes doivent rester des échecs explicites.

## 4. Analyses, relations et connaissances

- [ ] Comparer une mesure simple à un résultat attendu fourni par le client :
  population, grain, unité, période, versions historiques et exclusions explicites.
- [ ] Tester erreurs SQL, droits insuffisants et source indisponible : ni zéro
  inventé ni résultat précédent présenté comme mesure courante.
- [ ] Vérifier une relation composée avec plusieurs clés, conditions temporelles
  et cas sans correspondance. Aucune condition ne doit disparaître à l'enregistrement.
- [ ] Déposer annotation et jointure via MCP : proposition privée persistée,
  badge et fiche hors chat. Aucun texte, argument, reçu, identifiant ou compteur
  privé ne fuit vers un autre participant de la conversation.
- [ ] Seul le demandeur accepte/refuse la version exacte. Avant certification,
  vérifier l'usage personnel dans une autre conversation privée du même espace
  et le refus d'exploitation par un collègue.
- [ ] Faire certifier par un steward autorisé, puis exploiter la version publiée
  avec un second utilisateur. Tester consultation sans exploitation, refus de
  certification, correction, archivage motivé et retrait explicite.
- [ ] Réviser après certification : l'ancienne version publiée reste stable jusqu'à
  son remplacement autorisé. Tester deux décisions concurrentes et leurs conflits
  de révision ; un reçu rejoué ne produit aucun doublon.
- [ ] Vérifier par la loupe : une opération malgré double clic, conversation liée,
  original conservé si panne, annulation ou résultat sans proposition. Aucun
  accord ni compte d'un autre utilisateur ne peut être utilisé.
- [ ] Sur une relation `unknown`, distinguer règle attendue et observation datée.
  Tester absence de mesure, population vide, contradiction et mesure d’une ancienne
  version. Une observation `1:1` reste compatible avec une attente `N:1` ; une
  preuve déclarative seule n’apparaît pas comme contrôle enregistré.
- [ ] Compléter la cardinalité d’une relation acceptée ou certifiée du demandeur :
  ouvrir le réexamen, contrôler la définition complétée et déposer son assistance.
  Vérifier même objet, nouvelle proposition privée et anciennes versions exploitées
  inchangées jusqu’à acceptation puis certification. Refuser un changement des
  conditions, un dépôt non contrôlé, une assistance périmée, un autre demandeur
  ou une révision concurrente ; un double clic ne crée pas deux tâches.
- [ ] Vérifier la recherche d'annotations existantes, leurs conditions et leur
  influence sur une nouvelle analyse ; une règle déclarée n'est pas une mesure.
- [ ] Après `validate_join`, suivre l'action de dépôt préparée par le serveur :
  même définition complète, contrôles et droits revérifiés, aucune écriture KM
  dans le producteur de mesure lui-même. Le coordinateur peut enchaîner un dépôt
  séparé autorisé derrière le même MCP ; chaque opération conserve son reçu.
  Refuser une assistance d'un autre acteur, fil ou état source.
- [ ] Proposer deux fois le même constat via des alias différents : un objet,
  une version et une notification. Une variante proche exige la comparaison des
  versions courantes et un motif de nouveauté ; acceptation et certification
  restent des décisions humaines distinctes.
- [ ] Tester une demande de publication autorisée, puis une analyse ordinaire :
  les sorties documentaires doivent rester dans le périmètre autorisé de la
  conversation, sans accord supplémentaire. Aucun script, input ou document
  commun ne doit être modifié au nom de cette autorisation de publication.
- [ ] Vérifier les contrôles de preuves : distinguer traçabilité, couverture et
  validité métier ; aucune réserve technique sans effet ne doit masquer le résultat.
- [ ] Si ces fonctions sont activées, tester les lectures CSV/Excel, les recherches
  et exports de fichiers, ainsi qu'un rapport de coûts sur des journaux et tarifs
  autorisés. Une consommation ou un tarif indisponible ne vaut pas zéro.
- [ ] Pour les sources protégées, tester ouverture autorisée, expiration et refus
  après fermeture. Recetter séparément les seuils et le monitoring qualité configurés.

### Documents et références

- [ ] Déposer CSV, XLSX, MD et PDF ; vérifier octets, version, extraction et
  localisateurs. Tester faux type, encodage, limite, PDF scanné/chiffré, formule
  XLSX sans cache et contenu actif : aucune exécution ni lecture inventée.
- [ ] Interrompre/rejouer un dépôt, reprendre une extraction échouée et joindre
  explicitement les documents prêts au message suivant. Le simple dépôt ne
  déclenche aucune analyse. Séparer inputs immuables et outputs publiés.
- [ ] Créer CSV, XLSX, MD et PDF via les outils disponibles sans dialogue d'accord
  supplémentaire. Tester aussi jointure de fichiers, export SQL et nouvelle version
  d'une sortie publiée : anciennes versions conservées et aucun consentement demandé.
- [ ] Refuser toute écriture IA sur input ou document commun, toute adoption d'une
  cible existante non publiée et tout accès sans droits. Vérifier conflits de version,
  révocation avant publication, provenance et téléchargement sous droits courants.
- [ ] Sur un XLSX déposé, demander un onglet par acheteur avec synthèse : chaque
  ligne doit apparaître une fois dans les partitions, avec identifiants, dates,
  montants et formats conservés. Tester deux identifiants portant le même nom,
  noms longs/interdits, collision de casse et clé absente. Réconcilier les sommes.
- [ ] Enchaîner typage décimal, calcul, filtre, agrégation et pivot ; vérifier
  précision, dénominateurs et provenance. Consolider plusieurs feuilles et refuser
  un schéma incompatible en mode strict. Contrôler tableaux, formats et formules.
- [ ] Provoquer une erreur au milieu d'un lot : aucune sortie partielle. Rejouer
  exactement le lot : une seule version. Modifier la source après inspection :
  conflit d'empreinte. Retirer les droits : refus avant publication.
- [ ] Vérifier la réouverture du XLSX enregistré, la conservation des feuilles
  étrangères au lot et la limite explicite du recalcul des formules natives.
  Refuser code arbitraire, macros, liens actifs et expansions hors plafonds.
- [ ] Sous Linux, transformer et relire un classeur synthétique volumineux dans
  le vrai worker à 512 Mio ; vérifier valeurs, types, formats, liens, commentaires
  et texte enrichi. Tester décimaux équivalents, zéro signé et dates ; une cellule
  altérée après sérialisation doit empêcher la publication, sans échantillonnage.
- [ ] Tester une limite mémoire héritée plus basse et l'export XLSX dans le worker :
  aucune augmentation de cette limite. Provoquer `MemoryError`, signal, délai et
  reçu invalide ; codes distincts, diagnostic privé borné, aucun contenu brut
  exposé et aucune publication partielle. Un refus d'application de la garde
  doit précéder l'exécution documentaire.
- [ ] Copier une feuille au-delà du plafond cumulé de cellules : refus avant
  création de la copie lorsqu'elle doit être matérialisée.
  Vérifier la conservation de la cible existante et le parcours ajoutant une
  synthèse directement à un détail conservé.
- [ ] Exécuter un plan de 53 opérations comprenant des conversions, six synthèses
  issues du même détail, des styles et graphiques via le vrai service de fichiers,
  sur 19 531 lignes et 22 colonnes synthétiques : plafond mémoire de 512 Mio et
  délai de service inchangés. Contrôler toutes les valeurs et les onglets, les
  agrégats, les origines, l'empreinte source et l'absence de sortie partielle.
- [ ] Comparer les branches optimisées aux opérations ordinaires sur des petits
  classeurs : types et décimaux, valeurs nulles, groupes vides, `first`/`last`,
  filtres et tris, formats et références. Une conversion en erreur avant un filtre
  doit toujours échouer. Tester un consommateur intermédiaire, une modification
  du détail entre deux branches et une formule dont la valeur n'est pas calculée.
- [ ] Vérifier que la provenance compacte restitue toutes les origines dans leur
  ordre et conserve le plafond logique de références. Un dépassement de cellules
  dans le résultat final reste refusé, même pour une branche optimisée. Distinguer
  les durées de phases et le maximum RSS du processus dans les reçus de performance.
- [ ] Vérifier qu'un nouveau tour Codex est admis avec le catalogue compact,
  puis consulter le contrat Excel complet par découverte ciblée. Aucun contrat
  différé ne doit être répété dans tous les schémas du catalogue initial.
- [ ] Ouvrir un objet cité et demander un échantillon borné ; vérifier colonnes,
  commentaires et annotations. Tester objet renommé, supprimé, ambigu, interdit
  ou metadata-only, puis révocation pendant lecture ou téléchargement.

### Proactivité ciblée et périmètres de connaissances

- [ ] Partir d’un KM vierge et d’une question métier sans liste d’outils. Les
  objets effectivement consultés doivent permettre de sélectionner les relations
  pertinentes, même lorsque le vocabulaire métier diffère des noms physiques ou
  que le traitement utilise une autre couche. Aucun nom de domaine ne doit être
  codé dans le moteur générique.
- [ ] Pour une relation ciblée sans grain, vérifier que les colonnes et la
  définition complète restent accessibles et que la synthèse n’est pas annoncée
  prête prématurément. Soumettre une hypothèse explicite à `validate_join` ; une
  simple déclaration ou un profil de volume ne valide pas l’unicité.
- [ ] Vérifier que les contrôles et dépôts fermés peuvent s’enchaîner côté backend
  derrière le même MCP. Deux prédicats partageant une comparaison conservent
  leurs deux contrôles, sans répéter cette comparaison ni étendre l’analyse à
  des branches incidentes.
- [ ] Après mesures, comparer les connaissances accessibles puis proposer les
  conclusions nouvelles et durables. Deux faits distincts sur la même table
  restent distincts ; une relation complète déjà proposée peut suffire pour le
  fait relationnel correspondant. Aucun quota de propositions n’est imposé.
- [ ] Proposer via MCP des annotations de schéma, table, colonne et population
  `data`. Pour cette dernière, conserver la ressource exacte, les conditions
  typées et la colonne facultative, à l’écriture, à la recherche, à la correction,
  à l’acceptation et à la certification. Refuser une condition sans portée `data`
  et tout élargissement implicite d’une population vers la table entière.
- [ ] Vérifier séparément la conservation des annotations historiques de portée
  `source` : le service sait les relire, mais `doc_add` ne propose pas ce niveau.
- [ ] Deux populations différentes ou deux conclusions indépendantes ne doivent
  pas fusionner ; deux formulations équivalentes sur la même population doivent
  passer par la comparaison. Une annotation globale ne vaut pas preuve d’un
  constat filtré. La découverte sans droit de détail ne doit pas révéler les
  littéraux privés des conditions.
- [ ] Vérifier qu’une erreur de dépôt avant admission est visible, qu’un reçu
  d’écriture existant prime sur une erreur de restitution et qu’une interruption
  exige une réconciliation sans rejeu automatique. La reprise historique est
  limitée au même acteur et à la même conversation, avec droits courants.
- [ ] Vérifier une réponse finale unique : messages courts pendant les contrôles,
  puis une synthèse après les vérifications ciblées. La capitalisation facultative
  ne retient pas une réponse étayée et ne provoque pas de réécriture complète en
  boucle. Une absence de nouveauté durable n’est pas un échec de l’analyse.

## 5. Conversation, bureau et web

- [ ] Depuis le hub, ouvrir conversations, KM et Administration selon les droits.
  Vérifier les filtres/pagination KM, historiques, motifs et réglages de diffusion,
  puis création de profil, affectation et nouvel espace isolé dans Administration.
- [ ] Vérifier premier message, libellés précis par outil, réponse progressive et
  ordre « appels → message intermédiaire → nouveaux appels → réponse finale ».
- [ ] Vérifier les compteurs propres à chaque groupe, en direct puis après reprise.
- [ ] Envoyer une question, écrire le brouillon suivant pendant la réponse,
  interrompre puis changer de conversation : aucun texte ou retour tardif ne fuit.
- [ ] Créer, rechercher, renommer et supprimer une conversation avec confirmation ;
  un travail actif doit bloquer sa suppression.
- [ ] Vérifier titres longs, clavier, fenêtre étroite, copie, tableaux, code et
  Mermaid. Aucun débordement ne doit rendre une action inaccessible.
- [ ] Vérifier tokens et capacité mesurés. Une mesure absente ou un seuil de
  compactage non communiqué reste inconnu, jamais estimé comme une certitude.
- [ ] Couper puis rétablir le réseau : reprendre les événements sans réenvoyer la
  question. Fermer le client : le backend et ses données doivent rester disponibles.
- [ ] Refaire les parcours sur chaque interface, plateforme et fournisseur livrés.
- [ ] Vérifier focus, zoom 200 %, contraste, réduction des animations et petits
  écrans ; aucune violation grave/critique d'accessibilité sur les parcours centraux.

## 6. Exploitation et décision de livraison

- [ ] Sur une copie de l'ancien état SQLite puis PostgreSQL, migrer explicitement ;
  comparer toutes les autorités, identités, compteurs, relations, annotations et
  empreintes. Rejouer la migration : aucun doublon ni modification des données.
- [ ] Faire échouer le dispatcher : readiness `503`, puis `200` après rétablissement.
  Tester acquisition partielle, erreur de fermeture et tâche résistant à l'annulation :
  toutes les ressources sont tentées, les erreurs sont conservées et les verrous libérés.
- [ ] Refuser un schéma inconnu sans migration partielle ni verrou abandonné.
  Réinstaller le paquet ; une dépendance absente doit produire un échec explicite.
- [ ] Exécuter `knowledge-inventory` puis `migrate-knowledge` sur la copie : reçus
  exacts, auteurs/sources mappés, relations complètes et aucune certification
  héritée. Un `cutover_ready=false` reste un échec de bascule à traiter.
- [ ] Avec le rôle PostgreSQL applicatif, tester les lectures SQL sans filtre sous
  deux identités : conversations privées, partage, révocation, sources figées,
  états natifs et fichiers. Une connexion réutilisée ne conserve aucune identité.
- [ ] Faire progresser deux conversations indépendantes pendant qu'une écriture
  est bloquée ; vérifier l'ordre des événements dans chacune, les conflits de
  révision et la disponibilité HTTP.
- [ ] Arrêter les écrivains, sauvegarder toutes les autorités et fichiers privés,
  restaurer dans une cible neuve ; vérifier conversations, relations complètes,
  annotations, hashes de preuves, marqueurs de volumes et octets CSV/PDF.
- [ ] Répéter l’archive complète v4 sur SQLite et PostgreSQL avec un espace créé
  dans l’administration puis désactivé : conserver sa configuration, sa KM, les
  originaux déposés, les sorties et documents communs après relocalisation.
  Refuser une archive altérée et une autorité cible déjà présente.
- [ ] Interrompre une restauration : le reçu doit bloquer le démarrage et une
  reprise explicite de la même archive doit aboutir sans écraser d’autres données.
- [ ] Avec le rôle applicatif restauré, lire et écrire sans droits d’opérateur.
  Aucun travail en attente, SDK, checkpoint ou accord ne doit être rejoué.
- [ ] Tester import `--dry-run`, mapping d’identités, rejet d’un acteur non mappé,
  réadmission de namespace et conflit de révision des connexions API.
- [ ] Tester redémarrage et mise à jour sur copie ; conserver les écritures récentes.
- [ ] Vérifier supervision, espace disque, délais, journaux sans secrets, rétention
  et procédure de support. Les identifiants de diagnostic restent hors réponse métier.
- [ ] Faire valider les réponses de référence et les règles client par un référent
  métier. Documenter les limites restant acceptées et les contrôles non réalisés.

La livraison nécessite un accord sur le périmètre réellement recetté : paquet,
plateformes, fournisseurs, sources et droits. Un succès local ou en démonstration
ne couvre pas automatiquement l'environnement d'entreprise.

## Contexte et résultats volumineux

- [ ] Lancer `uv run python tools/qualify_context_delivery.py --output dist/qualification/context-delivery.json` :
  vrais outils, graphe synthétique déclaré, zéro modèle payant et aucune source externe.
- [ ] Vérifier index complet compact, détails demandés par nom, version modifiée
  entre pages, absence de répétition du catalogue et contrats originaux conservés.
- [ ] Lire un résultat dépassant une fenêtre, ses champs et un SQL complet en
  plusieurs pages ; comparer les empreintes, les grains, conditions et réserves.
  Le compteur d’analyses ne doit pas augmenter pour ces relectures.
- [ ] Demander un champ absent dans un objet ou tableau d'observation :
  `result_field_unavailable` fournit une action sans projection conservant
  `result_id`, `evidence_id`, chemin et `view_sha256` fournis. Suivre cette action,
  puis retirer l'accès : même preuve et même vue avant retrait, refus après
  retrait, aucun appel source ni modification du reçu initial.
- [ ] Retirer un accès ou partager la conversation entre deux pages : aucune
  ancienne copie privée ne doit repartir au modèle. Une offre KM expirée retire
  son action, sans rendre l’analyse historique illisible.
- [ ] Compacter un long historique : objectif, demande, conclusions avec réserves
  et références autorisées restent accessibles ; les paires appel/résultat restent
  cohérentes et le checkpoint complet demeure intact.
- [ ] Tester fenêtre inconnue, petite fenêtre, bloc isolé trop grand, résultats
  parallèles et notification tardive. Distinguer estimation, consommation réelle
  et seuil de compaction ; ne compter aucune estimation comme un coût facturé.
- [ ] Vérifier qu’un manque de place empêche une mutation avant son exécution et
  qu’une erreur après exécution conserve son reçu, sans rejeu ni changement de modèle.
- [ ] Vérifier une lecture paginée avec réservation active, puis la réconciliation
  des résultats déjà reçus dans le contexte natif : aucun double comptage. Un refus
  avant exécution reste visible et ne devient pas une consultation réussie.
- [ ] Sur un état isolé, exécuter `tools/qualify_methodology_behavior.py` avec des
  demandes naturelles et un oracle source indépendant, absent du contexte modèle.
  Vérifier mesures pertinentes, propositions privées, conditions complètes,
  comparaison de l'existant et absence de doublon au second échange. Conserver les
  conversations et la KM de recette ; distinguer cette observation réelle des fixtures.
- [ ] Demander deux fichiers puis ne mesurer que le premier : couverture refusée.
  Refuser reçu d'un autre fichier, nom ambigu, ancienne version et permission révoquée,
  y compris si le changement arrive pendant la revue. Exiger chaque fichier demandé.
- [ ] Tester le parcours documentaire sans mesure imposée, l'absence de droit de
  proposition, l'interdiction explicite de capitaliser, les grains non déclarés,
  le contrôle impossible et la reprise sans progrès. Aucun succès métier fabriqué.
- [ ] Vérifier que les revues internes n'ajoutent ni message utilisateur ni
  consultation au compteur, tout en conservant les messages intermédiaires et
  l'ordre des groupes d'outils après rechargement.
- [ ] Sur PostgreSQL, vérifier DATE/horodatage avec et sans fuseau, les changements
  d'heure et deux fuseaux de session différents. Sans normalisation déclarée,
  refuser la comparaison ambiguë ; après modification, refuser les anciennes offres
  KM sans rendre leurs observations historiques illisibles.

## Contrats et interactions entre modules

- [ ] Vérifier les capacités analytiques personnalisées, leur contrat de sortie
  strict et leur détection avant le premier appel ; comparer les revues et hooks.
- [ ] Tester les demandes d'absence, de comparaison et de montant, les périodes
  erronées, les filtres tautologiques et les sous-requêtes indépendantes. Aucun
  de ces cas ne doit fabriquer une couverture empirique.
- [ ] Produire une revue dépassant 160 Ko et vérifier la conservation des relations
  et périmètres complets dans le reçu, avec une projection modèle bornée en tokens.
  Retirer les droits entre deux lectures : le contenu conservé reste inaccessible
  sans autorisation courante, et aucune requête source n’est rejouée.
- [ ] Dépasser 1 Mo avec un résultat Unicode, fermer le processus, relire chaque
  page et comparer au reçu original. Retirer les droits entre deux pages.
- [ ] Collecter plus de 10 000 nœuds, rouvrir le graphe, altérer ou supprimer une
  page et forcer un rollback : aucune génération partielle ne doit être publiée.
- [ ] Comparer les opérations Excel communes avec et sans nouvelle opération,
  puis les modes explicites, les identifiants longs, les décimales et les dates.
- [ ] Interrompre la restitution entre deux événements puis redémarrer : aucun
  doublon, aucune nouvelle requête source, aucune nouvelle écriture KM/document.
- [ ] Migrer un état 0005 avec des données vers 0006 ; vérifier conservation,
  reprise et refus de l'ancien writer sur SQLite et PostgreSQL avec rôle non owner.

- [ ] Résumer un résultat chiffré après redémarrage du backend : mêmes faits et
  réserves, aucun nouveau calcul ni doublon KM. Refuser une reprise dont les
  preuves ne sont plus accessibles ; vérifier séparément une période nouvelle.
- [ ] Déléguer une lecture native : espaces de profil et journaux séparés, secrets
  de compte uniques, bail enfant distinct. Expirer ou annuler le parent et vérifier
  le refus immédiat ; un enfant ne doit ni libérer le bail de compte ni écrire au nom du parent.
- [ ] Avec un seul worker modèle, refuser la délégation avant toute création de
  session ou tâche enfant, sans bloquer le traitement principal.

- [ ] Vérifier le contrat de sortie des 77 outils et leurs branches PostgreSQL,
  SQLite, requêtes brutes et plans. Distinguer résultat vide et indisponibilité.
- [ ] Produire un batch partiellement échoué : blocs réussis conservés, erreur
  explicite, aucune donnée de pilote sensible ni répétition d'écriture.
- [ ] Relire un résultat de plus de 50 000 caractères et un résultat volumineux
  après redémarrage ; comparer exactement les valeurs et les limites au journal.
- [ ] Exporter des identifiants de plus de 15 chiffres et des chaînes commençant
  par `=` en Excel : exactitude préservée, valeurs littérales, conversions signalées.
- [ ] Recetter Sol 6.1 medium sur deux échanges, avec contrôles empiriques,
  proposition KM sans doublon, reprise, erreur contrôlée et absence de repli.
