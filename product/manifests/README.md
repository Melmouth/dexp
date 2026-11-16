# Manifestes du produit

[Documentation](../../docs/README.md) · [Architecture](../../docs/ARCHITECTURE/README.md) · [Recette](../../docs/INSTALLATION/RECETTE.md)

| Fichier | Autorité |
|---|---|
| `src/harness/product_manifest.json` | Nom, versions, contrats client/serveur/état, capacités et limites de qualification. |
| `components.json` | Inventaire des modules et fichiers distribuables, généré par `tools/source_inventory.py`. |
| `parity.json` | Contrats conservés, tests de référence, limites et empreintes des composants effectivement relus. |

Depuis le dépôt, `uv run python tools/source_inventory.py --check` vérifie
l’inventaire ; `uv run python tools/check_parity.py` vérifie le scellement et ses
références de tests. Après une modification, régénérer l’inventaire avec
`uv run python tools/source_inventory.py`, faire relire le delta, puis mettre à
jour explicitement les empreintes admises. Aucun builder ne doit approuver
silencieusement une nouvelle version de code.

Les migrations publiées et les fixtures de compatibilité restent immuables.
Les configurations client, secrets, connexions natives, états métier et archives
opérateur ne sont jamais intégrés à la release générique. Une signature du paquet
atteste ses octets et son éditeur ; elle ne remplace pas la recette de la
plateforme, des sources et des fournisseurs effectivement déployés.
