# Adapter le produit au client

[Documentation](../README.md) · [Déploiement](DEPLOY.md) · [Accès](ACCESS.md) · [Usage](../FUNCTIONNALS/USAGE.md)

Le nom du produit est **Data Explorer**. Les identifiants techniques `harness`
et `data-harness` conservent les contrats des installations existantes.

L'adaptation concerne le vocabulaire, la marque, le périmètre et les droits.
Elle ne doit pas introduire de règles métier présumées dans le noyau, ni remplacer
des observations par des affirmations commerciales.

| Élément | Emplacement | À adapter |
|---|---|---|
| Nom backend et documents | `src/harness/product_manifest.json`, champ `display_name` | Nom affiché par l'API, les exports natifs et les PDF ; aligner l'habillage web et bureau |
| Personnalité et restitution | `src/harness/clients/personality.md` | Ton, vocabulaire, conventions de restitution et de diagrammes |
| Parcours de travail | `src/harness/clients/routing.py` | Correspondance entre besoins métier et outils réellement disponibles |
| Règles communes et exports CLI | `src/harness/clients/policy.py`, `harness.clients` | Instructions partagées, agents et hooks exportés pour Codex/Claude |
| Habillage web et bureau | `apps/console/apps/web/src/harness-mode/brand.css`, composant `ProductBrand`, assets et icône bureau | Logo, couleurs, police et nom d'application ; reconstruire les artefacts |
| Périmètre client | Sources du `harness.toml` et espaces du serveur | Sources et capacités autorisées, sans réutiliser l'état d'un autre client |
| Nom de l'espace | `workspaces[].label` dans la configuration serveur | Libellé métier affiché ; conserver `id` pour préserver les comptes et les données |
| Identité entreprise et accès | Configuration serveur et profil bureau | Paramètres décrits dans [ACCESS.md](ACCESS.md) |

Une modification des instructions communes ou de l'habillage constitue une variante
du paquet produit : la versionner et la recetter. La marque et le ton des clients
natifs ne sont pas encore des réglages dynamiques du serveur. Le champ
`[harness].instructions` est consommé par le mode CLI `ask` ; le modifier ne
personnalise pas à lui seul les réponses Codex/Claude du produit.

Ne pas modifier manuellement un fichier exporté géré sans traiter son ownership ;
un conflit doit être résolu sans écraser les textes de l'utilisateur.

## Préparer l'arrivée chez le client

Le classement des colonnes se règle dans `[harness.search_ranking]` :
`source_priorities` associe les alias déclarés à des poids ; `schema_penalties`
contient des règles bornées `match`, `value`, `penalty`. Par défaut, le produit ne
privilégie aucun nom historique de base ni de schéma. Ces réglages ne prouvent
pas qu'une colonne est une clé métier ou qu'une correspondance est correcte.

- Fixer le nom affiché, la langue et les termes qui peuvent prêter à confusion.
- Définir les questions couvertes et les sources autorisées. Distinguer données
  accessibles, métadonnées collectées et informations encore non vérifiées.
- Remplacer les exemples de domaine, chemins, IdP et noms de sources ; ne copier
  ni identifiants de démonstration ni connaissances d'un autre client.
- Désigner qui peut lire, demander une modification, approuver et administrer.
  L'authentification entreprise reste distincte du compte privé du fournisseur LLM.
- Préparer les mentions utiles : propriétaire du service, support, confidentialité
  et conservation des données. Les faire valider par les responsables concernés.
- Vérifier le premier message, une réponse simple, un schéma et une proposition
  d'annotation dans les deux interfaces retenues.

## Conserver les contrats du produit

Les catégories d'annotation sont fixes : `warning`, `rule`, `deprecation`, `alias`,
`tip`, `correction`. Leur explication peut utiliser le vocabulaire du client ;
leurs valeurs ne deviennent pas des tags libres. Une proposition est un enregistrement privé en attente d'acceptation humaine ;
elle n'est ni une règle exploitable par défaut ni une certification. Les
connaissances d'un autre environnement ne sont pas préchargées.

Le modèle et les applicatifs restent interchangeables par leur configuration et
leurs adaptateurs. Les connecteurs restent backend ; l'orchestrateur MCP reste
l'unique point d'accès du modèle aux capacités métier. Ne pas ajouter une route
directe vers une base pour simplifier une personnalisation.

Les noms techniques de sources, tables ou outils ne sont pas des définitions
métier. Les relations, exclusions, unités et périodes viennent des observations
et des connaissances approuvées. Une marque ou un vocabulaire adapté ne constitue
pas une qualification des outils, des accès ou des règles du client.
