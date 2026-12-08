# Utilisation

[Documentation](../README.md) · [Architecture](../ARCHITECTURE/README.md)

## Se connecter au produit

Le serveur propose le mode choisi par l'organisation : identifiant et mot de
passe locaux, ou connexion SSO. Le même compte retrouve ses droits et son
historique dans le navigateur et le client bureau. Le compte du modèle se
connecte séparément, après l'accès au produit.

En mode local, remplacer un mot de passe temporaire lorsqu'il est demandé.
Le profil permet de changer son propre mot de passe ; une réinitialisation
administrateur impose un nouveau remplacement. Changer de login conserve
l'historique. Pour utiliser un autre compte, se déconnecter puis se reconnecter
avec ses identifiants. Une suspension retire l'accès, sans supprimer le travail.
En SSO, suivre le parcours de l'organisation pour les moyens de connexion.

## Espaces et conversations

Choisir un espace autorisé, une connexion disponible et un modèle, puis créer une
conversation. Son titre peut être proposé automatiquement, renommé, recherché
ou supprimé avec confirmation. Une conversation occupée ne peut pas être
supprimée. La suppression du fil ne supprime pas les connaissances et ne vaut
pas purge des traces d’audit.

Le partage est explicite. Un lecteur consulte les éléments autorisés ; un
contributeur qui lance une analyse utilise ses propres droits et sa connexion
admise. Ouvrir un fil partagé ne transfère ni les secrets de son propriétaire ni
ses accès aux sources. Voir [les accès](../INSTALLATION/ACCESS.md).

Une question peut être formulée en vocabulaire métier. Pour calculer un résultat,
préciser la période ou les exclusions connues évite une ambiguïté ; l’agent reste
chargé d’identifier les objets et les contrôles utiles. Une demande strictement
documentaire peut se limiter aux métadonnées. Une relation utilisée pour analyser
les données appelle des vérifications ciblées de ses clés et de ses conditions.
La démarche détaillée est décrite dans [l’orchestrateur](ORCHESTRATOR.md).

## Connexion, modèle et réglages

Deux modes utilisent le même backend, le même MCP et les mêmes contrôles :

| Mode | Connexion | Conditions |
|---|---|---|
| Natif | Compte Codex ou Claude autorisé | Client natif installé et qualifié, compte valide, capacité du fournisseur disponible |
| API | Instance déclarée par l’administrateur, dont LiteLLM | Endpoint, secret serveur, protocole et modèles configurés ; consommation selon la facturation de cette connexion |

Le sélecteur expose les modèles et options admis pour la connexion. La présence
d’un alias LiteLLM ne prouve pas l’accès au modèle sous-jacent. Le serveur conserve
le choix demandé et les confirmations réellement reçues du fournisseur ; il ne
présente pas un alias comme une preuve indépendante de l’identité du moteur.
Il n’existe pas de repli implicite vers un autre compte, modèle ou mode API.

Les changements de modèle ou d’effort confirmés s’appliquent aux échanges suivants.
Les réglages compatibles sont conservés et leur modification est bloquée pendant
un travail actif. Changer de fournisseur ou de compte peut nécessiter une nouvelle
conversation pour préserver la cohérence du contexte.

## Saisie, suivi et reprise

Entrée envoie ; Maj+Entrée ajoute une ligne. Le texte accepté quitte la saisie et
un nouveau brouillon peut être préparé pendant la réponse, sans envoi automatique.
Le bouton d’interruption demande l’arrêt ; une écriture déjà engagée peut avoir
une issue à réconcilier avant tout nouvel essai.

Le serveur enregistre le bandeau d’accueil une fois, lors du premier travail admis
de la conversation principale. Les messages intermédiaires restent à leur place :
un groupe de consultations, un message, puis un nouveau groupe. Chaque groupe a
son compteur et peut être ouvert pour examiner les outils et leurs états.
La synthèse utilise une zone de réponse stable après les contrôles ciblés.

L’historique est chargé progressivement. **Charger les échanges précédents**
permet de retrouver les premiers messages lorsqu’ils ne sont pas dans la page
actuellement chargée. Revenir au dernier échange rétablit la lecture de la fin du
fil. Fermer le client ne ferme pas le backend ; les événements enregistrés sont
retrouvés à la reconnexion, sans rejouer les outils pour les réafficher.

Le compteur de contexte indique la dernière valeur disponible et sa capacité
connue. Il distingue mesure du fournisseur et estimation ; il ne représente pas
la consommation cumulée. Une ancienne conversation ou un changement de modèle
peut attendre une nouvelle mesure. Un seuil de compactage non communiqué reste
inconnu. Les coûts et impacts sont détaillés dans [les outils](TOOLS.md#usage-coûts-et-infrastructure).

## Résultats, schémas et connaissances

La réponse présente les conclusions, les sources lisibles et les limites utiles
à leur interprétation. Les identifiants internes restent dans les détails des
outils. Les schémas privilégient Mermaid : cliquer sur un diagramme ouvre la vue
agrandie, avec zoom et déplacement. Le code et la copie permettent de réutiliser
le schéma. Un dessin lisible ne prouve pas une couverture exhaustive du lignage.

L’agent peut proposer des connaissances sans demande supplémentaire lorsqu’il a
le droit de le faire. Le compteur, **Mes propositions** et KM donnent accès aux
annotations et relations à accepter, même si le fil source a été supprimé. Le
demandeur accepte la version exacte ; le steward certifie ensuite sa diffusion
selon la politique de l’espace. La création d’une proposition ne nécessite pas
d’accord dans le chat. Voir [le cycle KM et ses périmètres](KNOWLEDGE.md).

Les références d’objets ouvrent leur fiche autorisée. Un échantillon de lignes est
consulté sur demande, avec sa date, sa limite et les droits courants. Une mesure
manquante ou un outil en échec reste explicitement signalé : voir
[les preuves et leurs limites](EVIDENCE.md).

## Documents de la conversation

L’onglet **Documents** réunit les documents déposés et les sorties produites dans
le fil. Déposer un CSV, XLSX, Markdown ou PDF par la sélection de fichier ou par
**glisser-déposer dans la barre de saisie**, puis écrire le message qui précise le
travail demandé. Le téléversement seul ne déclenche pas une analyse.

Pour les sorties créées, une ligne représente le document courant ; ses versions
précédentes sont accessibles dans un historique repliable. Le compteur compte les
documents, pas leurs sauvegardes successives. Un PDF regroupe sa source Markdown,
qui reste téléchargeable. Un Markdown indépendant ou modifié après ce rendu reste
visible comme document distinct. Les pièces jointes d'une ancienne réponse gardent
les versions produites pendant cet échange.

Le dépôt et la préparation du texte ont des états distincts. Les documents doivent
être prêts avant leur envoi au modèle. Le même contenu déposé deux fois dans la
même conversation est reconnu et n’est pas dupliqué. Les originaux restent immuables.
Un PDF sans texte exploitable est signalé ; aucun OCR implicite n’est exécuté.

Saisir `@` ouvre la recherche des documents disponibles. Une référence
`@{nom du document}` joint le document déjà déposé au message. Si plusieurs versions
portent le même nom, les choisir dans la liste ; une référence inconnue ou non prête
empêche l’envoi. Un message peut référencer jusqu’à 20 documents.

## Produire un livrable

La création d’un document, d’un export ou d’une nouvelle version de sortie se fait
sans confirmation supplémentaire pour les formats pris en charge. Les permissions,
limites de taille, droits source et contrôles de publication restent applicables.
Un fichier déposé ne peut pas être écrasé ; un conflit sur une sortie ou une source
modifiée doit être résolu avant publication.

Pour Excel, demander par exemple « un onglet par acheteur et une synthèse »,
« regroupe ces feuilles » ou « croise les montants par acheteur et par mois ».
Le fichier existant peut être repris sans réinterroger la source. Les opérations
sont déclaratives ; les identifiants, dates et formats sont conservés dans les
transformations prises en charge. L’échec d’un lot empêche sa publication entière.
Les formules natives nécessitent leur recalcul dans Excel ; le serveur n’exécute
ni macros ni connexions externes.

Le PDF est publié à partir d’une version Markdown déterminée, avec son lien source.
La couverture reprend titre et sous-titre. Un Mermaid pris en charge est ajusté
sur une page dédiée, en portrait ou paysage selon ses dimensions, sans découper
le diagramme sur plusieurs pages. Les anciennes versions restent téléchargeables.
Les limites et types de transformations sont précisés dans [le catalogue des outils](TOOLS.md#fichiers-et-exports).
