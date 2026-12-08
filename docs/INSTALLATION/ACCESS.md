# Accès et permissions

[Documentation](../README.md) · [Déploiement](DEPLOY.md) · [Architecture](../ARCHITECTURE/README.md)

Trois accès sont indépendants : le compte produit, le compte du fournisseur de
modèle et les comptes techniques des sources. Aucun ne remplace les autres.

## Identité locale ou SSO

`authentication_mode` choisit explicitement `local` ou `oidc` (valeur par défaut).
En mode local, le serveur gère identifiant, mot de passe, état du compte et
sessions. En mode OIDC, l'IdP authentifie l'utilisateur ; les identifiants locaux
restent conservés mais ne permettent pas de contourner le SSO. Une panne IdP
n'active jamais le login local. Changer ce champ seul ne bascule pas un état déjà
admis : suivre la [procédure opérateur](OPERATIONS.md#changer-de-mode-didentité).

Pour OIDC, renseigner issuer, audience, JWKS, endpoints d'autorisation et de jeton,
client et URI de retour. Déclarer cette même URI auprès de l'IdP. Associer les
groupes aux espaces et réserver `operator_groups` aux opérateurs. Les liens
`issuer` + `subject` vers un `user_id` sont explicites ; un email ou nom identique
ne fusionne jamais deux comptes. L'identifiant interne reste stable lors d'un
changement de login ou de méthode de connexion.

Pour le premier administrateur local, arrêter le serveur et utiliser
`harness-product prepare-local-accounts --config /chemin/server.json --quiescent
--input-file /chemin/prive/comptes.json`. Le fichier JSON contient une liste
`accounts` ; chaque entrée indique `username`, `password`, `display_name`,
`credential_admin` et un `user_id` stable obligatoire. Pour reprendre une identité
existante, utiliser sa clé exacte ; pour une nouvelle identité, choisir une clé
unique et la conserver dans le manifeste opérateur. Le login ne sert pas de clé
de rejeu après son renommage.
Le répertoire doit être en mode 0700 et le fichier en 0600, possédés par
l'opérateur, sans lien symbolique. `--input-stdin` accepte le même JSON depuis
un gestionnaire de secrets. Aucun secret ne passe en argument de commande ni
dans le résultat. Le mot de passe temporaire doit être remplacé à la connexion.
La commande conserve un compte déjà préparé, y compris son login modifié et son
mot de passe ; elle ne sert pas à rétablir des droits retirés.

L'autorité **d'administration des identités** (`credential_admin`) porte sur
l'ensemble du serveur : création des comptes locaux, login, réinitialisation du
mot de passe et suspension. Elle est distincte du profil `admin` d'un espace,
qui gère ses affectations et ressources. Avoir ce profil n'autorise pas à modifier
les moyens de connexion d'un utilisateur partagé avec un autre espace. Le dernier
administrateur d'identités accessible est protégé. La récupération hors HTTP est
décrite dans [Exploitation](OPERATIONS.md#récupérer-un-administrateur-local).

Renseigner `allowed_hosts` et `allowed_origins` avec les seules adresses approuvées.
Les deux modes utilisent HTTPS en déploiement client. Le cookie HTTP de la démo
reste une exception limitée à sa factory loopback explicite.

Les quotas de connexion locale sont partagés dans l’autorité de persistance :
par défaut 12 tentatives par identifiant, 40 par pair réseau et 300 pour le tenant
sur une fenêtre de 300 secondes. Les paramètres serveur `local_login_account_limit`,
`local_login_peer_limit`, `local_login_global_limit` et `local_login_window_seconds`
permettent d’adapter ces limites au déploiement. Le serveur ne fait pas confiance aux
en-têtes d’adresse transmis par un client : derrière un reverse proxy, les usagers
partagent son quota réseau. Dimensionner ce quota et appliquer aussi une limitation
à l’entrée du proxy ; un dépassement renvoie HTTP 429, sans repli d’authentification.

## Espaces, profils et partage

Un espace géré déclare ses propriétaires ; le premier utilisateur ne devient pas
administrateur. En mode local, `owner_users` et les utilisateurs explicitement
autorisés désignent leurs `user_id` internes, jamais leurs logins modifiables.
Le nom d'espace affiché dans l'administration et les conversations vient du même
libellé effectif : la configuration initialise ce nom, puis un renommage enregistré
prend la priorité. Un ancien libellé égal à l'identifiant, encore en révision 1,
reprend le nom configuré. Renommer ne change ni l'identifiant, ni les chemins, ni
les comptes modèles ou l'admission des conversations existantes. Un changement
de configuration opérateur reste soumis aux contrôles de réadmission. L'administration affecte des profils cumulables par espace :
`admin`, `user`, `viewer` et `steward` sont des templates, complétés par des profils
personnalisés. Les anciens rôles `viewer/analyst/curator/owner` restent une projection
de compatibilité ; ils ne remplacent pas les permissions actuelles.

`product.admin` ouvre l'administration ; les permissions de gestion des comptes,
profils, espaces et connexions restent distinctes. Un Admin n'est pas automatiquement
AI Steward. La revue, la certification et les politiques KM exigent leurs droits
propres et l'accès à toutes les sources concernées. Un Viewer ne peut ni lancer
une analyse ni utiliser une connexion modèle du seul fait qu'il lit une conversation.

Modifier les affectations dans Administration, avec leur révision attendue. L'API
de recherche exacte permet à l’administrateur d’un espace de retrouver un compte
préparé par l’administrateur des identités : login local exact ou `user_id` en SSO.
Elle ne donne ni mots de passe ni affectations aux autres espaces et n’accorde aucun
droit avant l’enregistrement explicite de l’affectation. L'API
historique d'écriture des membres ne remplace pas ce parcours. Une suspension peut
porter sur un seul espace ; elle ne supprime pas le compte ou ses autres droits.
Les profils ne donnent jamais un accès source supérieur au périmètre opérateur.

Une conversation est privée par défaut. Un partage explicite donne `reader` ou
`contributor` à un membre dont les droits couvrent toutes ses sources historiques.
Un contributeur sélectionne sa propre connexion : aucun contexte SDK opaque ni
compte de l’auteur ne lui est transmis. L’historique visible autorisé peut être
rejoué dans son nouveau contexte. Révocation et expiration sont revérifiées avant
les outils, accords, publications et téléchargements.

## Comptes des modèles

Les profils restent désactivés tant que le binaire, le modèle, les réglages et le
parcours natif ne sont pas qualifiés pour l'usage prévu. Les exemples ne contiennent
aucun compte prêt à l'emploi. La préparation d'un profil ne l'active pas.

En mode natif, chaque utilisateur utilise son compte privé, via le parcours officiel du fournisseur.
Ne pas partager un jeton d'abonnement ni copier des identifiants dans le navigateur,
le profil bureau ou une configuration publique. Les permissions du produit et les
conditions du fournisseur doivent être vérifiées séparément. Un test local ne vaut
pas autorisation de déploiement commercial.

Les connexions API sont définies par l’opérateur avec leur périmètre de tenant,
espaces et utilisateurs, endpoint autorisé, protocole et référence ENV de clé.
Le client ne reçoit jamais la clé. Le registre est versionné : modifier le fichier
opérateur ne remplace pas automatiquement une configuration active ; appliquer
sa nouvelle révision avec `apply-provider-connections`.

Connexion, déconnexion et analyse natives partagent une exclusion par compte.
Une authentification est traitée par son hôte, même si le navigateur change d’API.
Après perte de propriétaire ou arrêt SDK non confirmé, le compte reste en
quarantaine jusqu’au nettoyage explicite de l’hôte et à une nouvelle authentification.

## Accès aux données

Déclarer les sources autorisées dans chaque espace et dans son `harness.toml`.
Les comptes lecteurs reçoivent uniquement les droits nécessaires. Les secrets SQL
restent côté opérateur/serveur ; les workers modèle ne les reçoivent pas.
Les droits du serveur n'accordent pas ces mêmes droits à une conversation.

Conserver la cohérence entre les permissions et sources de `workspaces[]` et celles
de l'espace. Ne pas ajouter de permission d'écriture pour résoudre une erreur de lecture.
La collecte initiale du catalogue est une opération opérateur explicite ; elle ne
modifie pas les droits des conversations.

`knowledge.propose` permet au modèle de persister une proposition privée sous
l'identité de son demandeur. Seul ce demandeur peut accepter ou refuser sa version
exacte. L'acceptation permet l'usage personnel autorisé ; elle ne publie rien à
l'espace. La certification d'un steward généralise cette version selon les ACL
de consultation et d'exploitation, toujours sous les droits sources courants.
Un partage de conversation ne partage pas ses propositions privées. Aucun accord
dans le chat n'est requis pour déposer une proposition : acceptation et
certification s'effectuent dans le KM, y compris après suppression de la conversation.
Une annotation de population (`scope=data`) conserve ses conditions exactes ;
leur consultation reste soumise aux droits courants et ne doit pas être déduite
d'un simple aperçu de découverte.

Une publication de fichier reste une action distincte, soumise aux droits
applicables. Créer, exporter ou publier une nouvelle version d'une sortie de la
conversation ne demande pas d'accord supplémentaire. Les documents déposés sont
des inputs immuables ; les sorties sont publiées séparément. La loupe crée une vérification liée sous la
connexion du demandeur, sans accepter ni supprimer la proposition d'origine.

## Réseau et stockage

Publier l'interface et les routes d'authentification/API sous HTTPS, derrière l'entrée
administrée. Garder le port applicatif privé et `/internal` inaccessible depuis
l'entrée publique. Le MCP interne est réservé aux workers admis.

En PostgreSQL, l’application utilise un rôle non propriétaire et non `BYPASSRLS`,
sans appartenance à un rôle privilégié. Chaque autorité logique possède ses tables
et une RLS forcée par namespace. Les ACL métier restent vérifiées par le noyau.
Les rôles sources sont distincts du rôle d’état du harnais et limités aux données
admises. La migration et la sauvegarde utilisent une identité opérateur séparée.

Protéger configurations, états, fichiers publiés, sauvegardes et homes natifs avec
des droits système adaptés. Les credentials natifs ont leur propre stockage et
ne font pas partie de la sauvegarde métier. Expurger les traces de support des
secrets et du contenu métier non nécessaire.

## Contrôles avant ouverture

- Refus d'un utilisateur hors groupe et isolation entre utilisateurs/espaces.
- Révocation et expiration prises en compte, y compris pendant une analyse.
- Aucune donnée ni connexion modèle héritée d'une démonstration.
- Refus d'une action non autorisée ou non approuvée, sans effet de bord.
- Absence de route interne publique et de secret dans le client ou les diagnostics.

Voir [déploiement](DEPLOY.md), [recette](RECETTE.md) et
[cycle des connaissances](../FUNCTIONNALS/KNOWLEDGE.md).
