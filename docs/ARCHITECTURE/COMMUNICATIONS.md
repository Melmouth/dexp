# Communications entre scripts

[Architecture](README.md) · [Interfaces dynamiques](INTERFACES.md) · [Documentation](../README.md)

Index généré depuis le code par `python3 tools/documentation_inventory.py`. Le contrôle `--check` détecte un ajout, une suppression ou une modification de script.

650 scripts inventoriés ; bsh : 8, cjs : 1, js : 1, make : 1, mjs : 3, ps1 : 5, py : 459, sh : 2, sql : 74, ts : 48, tsx : 48.

Les imports Python sont lus par AST ; les appels indiqués sont uniquement ceux dont le nom provient directement d’un import résolu. Les imports TypeScript/JavaScript relatifs et `@/` sont résolus vers les fichiers locaux. Un import ne prouve pas une exécution. Les appels de méthodes sur des instances, callbacks, registres, chargements variables et communications réseau ne constituent pas un graphe d’appels statique complet : leurs contrats sont détaillés dans [Interfaces](INTERFACES.md), [Exécution](EXECUTION.md) et [Exploitation](OPERATIONS.md).

Les scripts shell, PowerShell, Make et SQL sont recensés avec leur empreinte ; leurs commandes et flux sont décrits dans [Exploitation](OPERATIONS.md) et [Sources](SOURCES.md). Aucun de ces scripts n’est exécuté pour produire cet index. Les bibliothèques externes, dépendances installées, artefacts générés, tests, fixtures, assets binaires et code natif tiers ne sont pas analysés comme des scripts du produit. Les fichiers T3 présents sont distingués du code propre ; leur provenance reste dans `apps/console/UPSTREAM.json` et `PRODUCT_PATCHES.json`.

## DEMO

<a id="script-ad7591a19c9e6bda"></a>
### `DEMO/acceptance/run.py`

Provenance : environnement. Empreinte : `fdefb92204c3008c0600d006e92139e79ddbc33062df65d93e6dd61fb30b87eb`.

Imports locaux : [src/harness/clients/discovery.py](#script-a3ec3872e62ac638)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456).

Appels via imports résolus : [src/harness/clients/discovery.py](#script-a3ec3872e62ac638)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456).

Frontières à résoudre à l’exécution : `httpx.Client` (ligne 516).

<a id="script-ddba48593605fc46"></a>
### `DEMO/deployment/__init__.py`

Provenance : environnement. Empreinte : `58fb4bccea0fc8e4968c8017780dcb3e7a98e8d53c4367ea5c53950396ce6027`.

Imports locaux : —.

<a id="script-b81d31acdff293c2"></a>
### `DEMO/deployment/backend_runner.py`

Provenance : environnement. Empreinte : `22eba3180c52d23037fed37db183666a14daabe96623ff003b2120d95fe16ba5`.

Imports locaux : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64).

Appels via imports résolus : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64).

<a id="script-ac7debb1f88195dc"></a>
### `DEMO/deployment/catalog_readiness.py`

Provenance : environnement. Empreinte : `e276e01d23b180403d0fca93c702e0cc5fdbada92900fee2eda68f51873cdf4b`.

Imports locaux : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf).

Appels via imports résolus : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf).

<a id="script-c7c4ddd8e661bbb9"></a>
### `DEMO/deployment/image_artifacts.py`

Provenance : environnement. Empreinte : `fb3a57e802ae156dfa88096bfe31eca7bb22bfc21c6cff43e883495cc6ad9f27`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 26), `subprocess.run` (ligne 232), `subprocess.run` (ligne 288).

<a id="script-193acc653c2852be"></a>
### `DEMO/deployment/manager.py`

Provenance : environnement. Empreinte : `3cbc553b60f32ccbe7882c12fba4c16b4755e49907c28e40e291be8b53276abd`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 117), `socket.socket` (ligne 703), `subprocess.Popen` (ligne 722), `socket.socket` (ligne 1043), `__import__` (ligne 1188), `__import__` (ligne 1190), `__import__` (ligne 1194), `os.execve` (ligne 1204).

<a id="script-744bbbcfe3a3eac8"></a>
### `DEMO/deployment/native_reuse.py`

Provenance : environnement. Empreinte : `d3855bd98abe6063b11b474843d60490dd93a97e9bc4d326fae392577eb8af34`.

Imports locaux : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [DEMO/deployment/manager.py](#script-193acc653c2852be)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-76436fac1aac036c"></a>
### `DEMO/docker-ready.ps1`

Provenance : environnement. Empreinte : `22e2492a5cecf590548e75bdef0a084a78685629d771a56a4497d734350abf6f`.

Imports locaux : —.

<a id="script-23f14b2e6becceca"></a>
### `DEMO/environment/demo_environment/__init__.py`

Provenance : environnement. Empreinte : `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`.

Imports locaux : —.

<a id="script-24a024de8ed3bd0e"></a>
### `DEMO/environment/demo_environment/__main__.py`

Provenance : environnement. Empreinte : `1cad5e9317e5ba769ac3c36784266abc5e331d4e3c9679b73c0f9f4bd4482c7c`.

Imports locaux : [DEMO/environment/demo_environment/api.py](#script-9ae3dab8ace21462)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/audit_visible.py](#script-c35993f14fba2625)<br>[DEMO/environment/demo_environment/private/oracles.py](#script-6e04905e30778e94)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/api.py](#script-9ae3dab8ace21462)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/audit_visible.py](#script-c35993f14fba2625)<br>[DEMO/environment/demo_environment/private/oracles.py](#script-6e04905e30778e94)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-9ae3dab8ace21462"></a>
### `DEMO/environment/demo_environment/api.py`

Provenance : environnement. Empreinte : `82c65f78c0ccbda80a5ce26063b6d13822d08cb1e144a4cd72572c7de3eda458`.

Imports locaux : [DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/private/world.py](#script-e57dcda97d8d9912)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-657df863127f8061"></a>
### `DEMO/environment/demo_environment/calendar.py`

Provenance : environnement. Empreinte : `147e745458278f67557ecfc9cf73c6cd7431badc4f8093c87d5c33afe589c0ee`.

Imports locaux : —.

<a id="script-fc54f4fe3b9323a1"></a>
### `DEMO/environment/demo_environment/database.py`

Provenance : environnement. Empreinte : `fdbbd6d9714bc8e2264a5a89946c966f5e0e839cbc149fe1f796a36ef9a8c3a3`.

Imports locaux : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Appels via imports résolus : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

<a id="script-641c5088a5667e5f"></a>
### `DEMO/environment/demo_environment/dbt/gold/macros/facts.sql`

Provenance : environnement. Empreinte : `4f0d8306bcedac15951fc0d5fb0dc038e9be4390b2c05cb9694cd8aa25475862`.

Imports locaux : —.

<a id="script-fdc0740b2f64c092"></a>
### `DEMO/environment/demo_environment/dbt/gold/macros/generate_schema_name.sql`

Provenance : environnement. Empreinte : `218ac52537e278ba3d337f81cf9e94b886521087dc8ea10ee6750bd5d1d18764`.

Imports locaux : —.

<a id="script-bb018f6dbbaf34fe"></a>
### `DEMO/environment/demo_environment/dbt/gold/macros/snapshot_dates.sql`

Provenance : environnement. Empreinte : `07e4b69d6aae69c2050b3f60405255252261bcef3bbc0940d26cacf0359c5a34`.

Imports locaux : —.

<a id="script-f9bb1859c9236418"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/d_date.sql`

Provenance : environnement. Empreinte : `a7f000f5fdc4b3c00c87a6cbdd07aea95f8fdefebb709cfb8b2e743701e659ef`.

Imports locaux : —.

<a id="script-f422d6d262d1ea72"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/d_exchange_rate.sql`

Provenance : environnement. Empreinte : `199bb2a9be3498ac42e3812a67417ee411dc22bbb37008b667ae6aab92c5917c`.

Imports locaux : —.

<a id="script-8ec548bef779889f"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_contract_coverage_allocation.sql`

Provenance : environnement. Empreinte : `f6a3535c9698b518e2a5b89c3139e782fbd4cb6ac511682698df8565d85702fc`.

Imports locaux : —.

<a id="script-6f13dbe1058dd0fd"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_goods_receipt_item.sql`

Provenance : environnement. Empreinte : `083e07af6319d601d3ea97bd871712fd2fc3b82bd38e340783bc6977908c3e74`.

Imports locaux : —.

<a id="script-d0363e83bb3e61d3"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_invoice_balance_daily.sql`

Provenance : environnement. Empreinte : `618079043a3b72b8cc8c7b22a37d0b0f12cb6bb166ab20eb4b56545eed4847fa`.

Imports locaux : —.

<a id="script-38c27792c765a62c"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_invoice_item.sql`

Provenance : environnement. Empreinte : `114b4eb42efea4ba553a03b9dc3920b25f722f3f06b6f6d0ca5126dd1b367e79`.

Imports locaux : —.

<a id="script-1b2adb6389324fb4"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_open_purchase_order_daily.sql`

Provenance : environnement. Empreinte : `50bcb6dac0d0669ab91989534d231b8e618b4bca5df0441ffd2796093af800b3`.

Imports locaux : —.

<a id="script-5403ddaea5b00028"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_payment_allocation.sql`

Provenance : environnement. Empreinte : `36d589ea533bbcbcdebdd2a3cd527de8e83cd856fa564b20e5fe01e2a6bacdf3`.

Imports locaux : —.

<a id="script-3616a4d49367fba7"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_purchase_order_item.sql`

Provenance : environnement. Empreinte : `a6d8d1c7e410d74d1f573a95fb56d4e9fc11441d10e4dd3d710c8e1eaacd68a4`.

Imports locaux : —.

<a id="script-a7b1ab3a1ba0eb93"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/f_spend_allocation.sql`

Provenance : environnement. Empreinte : `097942d32a873ae0555e87b4eb0a041a5a5dc1a00ce0a4b8fb9e041a11e9e8ff`.

Imports locaux : —.

<a id="script-5cad589f93a6c3e2"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_company.sql`

Provenance : environnement. Empreinte : `cbefff9559ecd4ec958146a995313449ef5ba246d491badc40235f6496422631`.

Imports locaux : —.

<a id="script-5af03de1151b182f"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_contract.sql`

Provenance : environnement. Empreinte : `49f789b116613f3510070d39519ab26dbdbb02706961203173014bec602321f8`.

Imports locaux : —.

<a id="script-19ae6158a2330af9"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_cost_center.sql`

Provenance : environnement. Empreinte : `a7eb1a430b70a6b2c81f6fb74093fc2468a64513e6f7d0bcfc75bd9363e46203`.

Imports locaux : —.

<a id="script-07b1cdd93022e91e"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_country.sql`

Provenance : environnement. Empreinte : `d48656a8a98165d6666f37f5f88e79808b45e992c169cefebb93487ca1a6ed1d`.

Imports locaux : —.

<a id="script-f49d273215eab40f"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_currency.sql`

Provenance : environnement. Empreinte : `708f245c842dbb62e6d72c3227e39492eb53abcca79cc47b8c3b1d6a6d0c2662`.

Imports locaux : —.

<a id="script-b9f6153ac73b2dbd"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_establishment.sql`

Provenance : environnement. Empreinte : `b296c24da999c42386a5dbc640ef102d2a4e5da172f6b026af358339552acbf5`.

Imports locaux : —.

<a id="script-ed500ee2f450c649"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_organisation.sql`

Provenance : environnement. Empreinte : `dbc09c9e91d339944351640061380b2a090d9fdf0436a7151cda023be51b7818`.

Imports locaux : —.

<a id="script-c0693180343d2a29"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_product.sql`

Provenance : environnement. Empreinte : `9d032eaa724e053f363233561b6c8c2c89774be1ef18f3ddf6955653d8222e23`.

Imports locaux : —.

<a id="script-55fda703bc67dd1e"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_product_category.sql`

Provenance : environnement. Empreinte : `1b7714595be81d416f3be9263a4c9311a207755338fad0fdab40514eedf6cff0`.

Imports locaux : —.

<a id="script-91a63c25153f6b29"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_region.sql`

Provenance : environnement. Empreinte : `b766af893d05003662d4ec03f99af53b703c790c74e8a773f3231459386697af`.

Imports locaux : —.

<a id="script-87163a60e2418632"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_supplier.sql`

Provenance : environnement. Empreinte : `c7f1d33e04189c6715b25511bd146467950e21732cb0bb1317109dd08dc538d5`.

Imports locaux : —.

<a id="script-04d68ef83784089c"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_supplier_group.sql`

Provenance : environnement. Empreinte : `f9534d764abea0590f86c8a10f54f06a5efc8a0f079f400ae639f6a27dbb36e6`.

Imports locaux : —.

<a id="script-3f9f352180a5bd85"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_unit.sql`

Provenance : environnement. Empreinte : `2a8cba9304fd1ec8cc4b965ba8695f47aca8f2212399d2758a636274c8bb8bf1`.

Imports locaux : —.

<a id="script-975983c17fb7ca5d"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_d_user.sql`

Provenance : environnement. Empreinte : `9a878ddff502015b68412219653b2fad801c8e506f5cfefd95354da9bc3d4d87`.

Imports locaux : —.

<a id="script-4f23b0a9a3c9124b"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_invoice_order_allocation.sql`

Provenance : environnement. Empreinte : `fb22afbc2f314554534fe0bae4ac53ee061a684246f7d23ef72a001945f018c4`.

Imports locaux : —.

<a id="script-64c8778c41ee2df1"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/g_security_organisation_access.sql`

Provenance : environnement. Empreinte : `1bdfe0d532eacb9d47e2fbe1275ea54e54bbd16d6f05e995c887d9e31c55d8bf`.

Imports locaux : —.

<a id="script-58a73e31df2b9a95"></a>
### `DEMO/environment/demo_environment/dbt/gold/models/gold/quality_findings.sql`

Provenance : environnement. Empreinte : `819e37d10a4793673844614aad83ebffa5e89c60caffeac5541ca80f394a44c2`.

Imports locaux : —.

<a id="script-d283763e9eef2c49"></a>
### `DEMO/environment/demo_environment/dbt/silver/macros/facts.sql`

Provenance : environnement. Empreinte : `2d6a13f4fc040d174b6f46e066770e404f954159087869b284e9bfde8e13cbf8`.

Imports locaux : —.

<a id="script-991ae23315a9ce83"></a>
### `DEMO/environment/demo_environment/dbt/silver/macros/generate_schema_name.sql`

Provenance : environnement. Empreinte : `218ac52537e278ba3d337f81cf9e94b886521087dc8ea10ee6750bd5d1d18764`.

Imports locaux : —.

<a id="script-c670a43586407ca1"></a>
### `DEMO/environment/demo_environment/dbt/silver/macros/snapshot_dates.sql`

Provenance : environnement. Empreinte : `07e4b69d6aae69c2050b3f60405255252261bcef3bbc0940d26cacf0359c5a34`.

Imports locaux : —.

<a id="script-27c89ccbf75dec76"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/contract.sql`

Provenance : environnement. Empreinte : `0e439ecefd201be080688ef6da55166e83e462c1d693fb0a492687ba2ab02394`.

Imports locaux : —.

<a id="script-cc4fc79ce6c2135d"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/contract_item.sql`

Provenance : environnement. Empreinte : `ce345d3fa7f834f9bf91b5f512614d5ec0b11c3d47afaad634a0609688b8d0d9`.

Imports locaux : —.

<a id="script-eaf7cc5151890ddc"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/contract_organisation.sql`

Provenance : environnement. Empreinte : `9555d2f903c5cd82b480b154a70cf28b6405aa7a33c5ccd03e97ed02d1fd3305`.

Imports locaux : —.

<a id="script-46bc8c0258c735a0"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/contract_supplier.sql`

Provenance : environnement. Empreinte : `296961909a337d599ea5a1d6848a9620683cde5a5270828322620a10a983c29f`.

Imports locaux : —.

<a id="script-d9fb5d7df0b1c5fb"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/contract_version.sql`

Provenance : environnement. Empreinte : `92288d473dfd4043256e3869e6694ab7cc37a55ba837ca9c061b4280b3ce0449`.

Imports locaux : —.

<a id="script-fd26500b6ee0ed20"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/credit_note_allocation.sql`

Provenance : environnement. Empreinte : `84e6597691576d50c91e3357527003203b0a90f35a9d3273b60abadd104f9112`.

Imports locaux : —.

<a id="script-5482db4ba9852e9b"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_company.sql`

Provenance : environnement. Empreinte : `c3777f8a8a1c5f7b61ca4bc7635663d2a42777161baae7766e1f607b110f877f`.

Imports locaux : —.

<a id="script-0c8d9e8513a0f708"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_cost_center.sql`

Provenance : environnement. Empreinte : `20831ed25a9e49639f98a581279decc4dfa2126d8aaec6e70449ef6fa27ad6b4`.

Imports locaux : —.

<a id="script-67d68edbd0483151"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_country.sql`

Provenance : environnement. Empreinte : `62127366a385abbe7e56d39fb65feaaed629e8b2dc011b89c15f9415d76f3fd1`.

Imports locaux : —.

<a id="script-67c052d624093fea"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_currency.sql`

Provenance : environnement. Empreinte : `784429f694a553a7227974c271e19473dc75cef41f14e18a62d5143978d2ece9`.

Imports locaux : —.

<a id="script-4d47f5dec31d2252"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_establishment.sql`

Provenance : environnement. Empreinte : `45436425d3597b21f67f9b519f0a390d7518252aaa97a6a89619a3914bf7aca4`.

Imports locaux : —.

<a id="script-0c68b16d75f35a08"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_organisation.sql`

Provenance : environnement. Empreinte : `b987d2ad6a4d39e4113a86d9adb00b7cb7ed71b30e3cd9187329621964e12151`.

Imports locaux : —.

<a id="script-69f8e0e3c14e5080"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_product.sql`

Provenance : environnement. Empreinte : `5c847a607a07d7e2c501bd97d218e3f5647b8ad92db48a43703a6e8d74d06105`.

Imports locaux : —.

<a id="script-3fb7b113b0f0b892"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_product_category.sql`

Provenance : environnement. Empreinte : `3d626a856d346f77d13c5820197c5163ef5ab4f2440125f7254a91ae5a22c081`.

Imports locaux : —.

<a id="script-31837d217a172a21"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_region.sql`

Provenance : environnement. Empreinte : `7795ecd508392a7d4506c449766109c34e1293dc7ca52116e68dce8f26eed7c0`.

Imports locaux : —.

<a id="script-3e8baeec0e924769"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_supplier.sql`

Provenance : environnement. Empreinte : `a6f893984371563c31dbb4045cd365db4b2f425fd3507ee3780f01e7247dbd9c`.

Imports locaux : —.

<a id="script-1bc4ebda06070fb5"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_supplier_group.sql`

Provenance : environnement. Empreinte : `d2119d0d84aaebd6993ec7628671fc5bb358400562f1bca8e34af638898bc169`.

Imports locaux : —.

<a id="script-fcacd38039887210"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_unit.sql`

Provenance : environnement. Empreinte : `7483eca16f084b40d4bc5edb227a6b59c55275bcadbe3b2c61e87bcb2b8212ec`.

Imports locaux : —.

<a id="script-e5041510696f8985"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/d_user.sql`

Provenance : environnement. Empreinte : `c6dd6bb33d8929303fa8a7e20a3e92bafa8fdd480160248e78603aa3724e3047`.

Imports locaux : —.

<a id="script-41d29d6e4c488346"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/document_revision.sql`

Provenance : environnement. Empreinte : `cc9697e3caeee50e99af62e7917456bb08ab6f2c938e8c6a6e093316a11edb22`.

Imports locaux : —.

<a id="script-76f50abff5baa36d"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/entity_identity.sql`

Provenance : environnement. Empreinte : `4363481c61230f9380937c2f4e1a8a5efeb361891d30233e03c1566b8eec7a09`.

Imports locaux : —.

<a id="script-f12bb23008349d77"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/entity_lineage.sql`

Provenance : environnement. Empreinte : `b90cb171948796e1402f889d98e00eff5dc04a25e6b62677bd0f24acb5fca4ed`.

Imports locaux : —.

<a id="script-dc404800c15e2f03"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/exchange_rate.sql`

Provenance : environnement. Empreinte : `66f3379fd104c06bda807e0b4def3841b3461288846e5b02f9366a45ef0b869e`.

Imports locaux : —.

<a id="script-218880cfa0529beb"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/goods_receipt.sql`

Provenance : environnement. Empreinte : `6121fdc0ff79f9f5105f78e50ea186f3b540435fd29952ca6c121adcf275f765`.

Imports locaux : —.

<a id="script-fd903b19a6c14f8a"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/goods_receipt_item.sql`

Provenance : environnement. Empreinte : `a3165f8a09dfb1295c5446066e002a2d6f65ce84febb39e1266fbfcd6a97cb87`.

Imports locaux : —.

<a id="script-f2d2198be01a3622"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/invoice.sql`

Provenance : environnement. Empreinte : `d31c21c8a952300b0d524f265201325b33a5c8c427b8be6310b55ba685a4d995`.

Imports locaux : —.

<a id="script-2db8cef065efe562"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/invoice_accounting_allocation.sql`

Provenance : environnement. Empreinte : `9d0da1f03e684eb0b7877ec47519b84e97083bdb248f1f1192f12d700e84ba70`.

Imports locaux : —.

<a id="script-46e7d9ac2753370c"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/invoice_item.sql`

Provenance : environnement. Empreinte : `68b1751e0edcaa943baf0cfe0d307ebc2f2910e12797c8f8f1e3f8c7447daf56`.

Imports locaux : —.

<a id="script-2b48110e78bbd06c"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/invoice_order_allocation.sql`

Provenance : environnement. Empreinte : `f1815b4fcf7ac71495f49c077e2d3ec1273f92888f710a5084038499b4398bb5`.

Imports locaux : —.

<a id="script-151addf624f33832"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/invoice_receipt_allocation.sql`

Provenance : environnement. Empreinte : `50b2927dbf03d0a7f8a808cf2dfc43a2491f66fd8db7e67e27b79bbbb81e7719`.

Imports locaux : —.

<a id="script-0d180f0f5bc3b745"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/payment.sql`

Provenance : environnement. Empreinte : `db1d8a833bba574e437cb7175e3bf98927fcfe1601b035ddc46503b1dc1e840d`.

Imports locaux : —.

<a id="script-42799b132bd029ed"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/payment_invoice_allocation.sql`

Provenance : environnement. Empreinte : `086478437c92e89f8cbdd35f274517d5a24b52ece9582c5237bdbf1fe870f113`.

Imports locaux : —.

<a id="script-f5e6073c615c3381"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/purchase_order.sql`

Provenance : environnement. Empreinte : `e320904fd1d4c178db0b179a06e74bcd3b465556192639fa63a11bd4634e190d`.

Imports locaux : —.

<a id="script-06cae1cc203c5a70"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/purchase_order_accounting_allocation.sql`

Provenance : environnement. Empreinte : `a9b6a54e137260de946a810ad77de4cb4044b41b80266c5da57dc4ec23de7b82`.

Imports locaux : —.

<a id="script-95262105db2ead33"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/purchase_order_item.sql`

Provenance : environnement. Empreinte : `801c6c602e4746f7d3be7b29c683d97a28135cbaaf0befe03fce8b3e6c33f190`.

Imports locaux : —.

<a id="script-1a00e965b0c68c66"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/security_organisation_access.sql`

Provenance : environnement. Empreinte : `2f7d800c482836b979a048c978e34019659e0a52ecd0bf06a87cb654dd79bf63`.

Imports locaux : —.

<a id="script-ce0869bbd758b3f5"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/silver/source_identity_map.sql`

Provenance : environnement. Empreinte : `e402b1dcd15ba18cacde1b4f2a23d4db963bdce6859c0cbe575a2ffb4daf4f3d`.

Imports locaux : —.

<a id="script-4edc5bfab19784e1"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/staging/scd_records.sql`

Provenance : environnement. Empreinte : `eb97c4fa384e23007d3e44a347ddea71f9dc7d39b0c067f20eebccfe1f31656d`.

Imports locaux : —.

<a id="script-a17ba60037cc466e"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/staging/stg_events.sql`

Provenance : environnement. Empreinte : `ba308595d3188d6d1aba00eb9e9de8e93ad1b40c5e48bd292188da08ac56aed3`.

Imports locaux : —.

<a id="script-23d7295e2d20eb91"></a>
### `DEMO/environment/demo_environment/dbt/silver/models/staging/stg_latest.sql`

Provenance : environnement. Empreinte : `cd81193a803c58c8051ccf278e16ea887adce9d6fff1eeb8355077f15709a13d`.

Imports locaux : —.

<a id="script-eef853a199d7e266"></a>
### `DEMO/environment/demo_environment/exposure.sql`

Provenance : environnement. Empreinte : `ee3cbd46168446d180e50e6bd7d40a7602a246bd6dea67b959be7ed4de98a8a8`.

Imports locaux : —.

<a id="script-c760bc2ec6158c77"></a>
### `DEMO/environment/demo_environment/metadata.py`

Provenance : environnement. Empreinte : `9d1115ea157d35e9eff18a6cce258407af5fecf4b416b3adb9bbe0e5c347e601`.

Imports locaux : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73)<br>[DEMO/environment/demo_environment/transform.py](#script-8ea63f2931a5085b).

Appels via imports résolus : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73)<br>[DEMO/environment/demo_environment/transform.py](#script-8ea63f2931a5085b).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 212).

<a id="script-a961db0136fc628d"></a>
### `DEMO/environment/demo_environment/pipeline.py`

Provenance : environnement. Empreinte : `f51651a3d45436b042068348c56d29b3ed5592a7e97f1f21a2277dabfd13ffae`.

Imports locaux : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/private/delivery.py](#script-82f028fe9e8be84d)<br>[DEMO/environment/demo_environment/private/world.py](#script-e57dcda97d8d9912)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73)<br>[DEMO/environment/demo_environment/transform.py](#script-8ea63f2931a5085b).

Appels via imports résolus : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/private/delivery.py](#script-82f028fe9e8be84d)<br>[DEMO/environment/demo_environment/private/world.py](#script-e57dcda97d8d9912)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73)<br>[DEMO/environment/demo_environment/transform.py](#script-8ea63f2931a5085b).

<a id="script-7ee1d9d62efcf348"></a>
### `DEMO/environment/demo_environment/private/__init__.py`

Provenance : environnement. Empreinte : `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`.

Imports locaux : —.

<a id="script-c35993f14fba2625"></a>
### `DEMO/environment/demo_environment/private/audit_visible.py`

Provenance : environnement. Empreinte : `87f2707019b6e90aade514019f8457868b05e6b9dfb3e606b7cd4b68879b6fa8`.

Imports locaux : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Appels via imports résolus : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

<a id="script-f554a10d1b945b78"></a>
### `DEMO/environment/demo_environment/private/control.py`

Provenance : environnement. Empreinte : `3d7c1d7a7188fdd0bca072720f9ac4f0150e98e24e0ecf7aa97e0bf59826bf03`.

Imports locaux : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-219ade7369322ae4"></a>
### `DEMO/environment/demo_environment/private/crash_probe.py`

Provenance : environnement. Empreinte : `4786ca5943e4d9752a2c078541cad480a960f308d8da34005c3bd0767f70fffb`.

Imports locaux : [DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-82f028fe9e8be84d"></a>
### `DEMO/environment/demo_environment/private/delivery.py`

Provenance : environnement. Empreinte : `7bdfc989383d97363309512cd263477dde72c70c83e4eafa295e9b19dfb90f27`.

Imports locaux : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-2ec75779933b4419"></a>
### `DEMO/environment/demo_environment/private/index_benchmark.py`

Provenance : environnement. Empreinte : `ff93de5f19b12059103e738fb7c82a2daad24845145244122b9c64d7968b0c93`.

Imports locaux : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78).

Appels via imports résolus : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78).

<a id="script-6e04905e30778e94"></a>
### `DEMO/environment/demo_environment/private/oracles.py`

Provenance : environnement. Empreinte : `6a32ebde1f7b14c1f7073f4b544968deff18359dfb7ce10aeea96014f0d3e319`.

Imports locaux : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-fa80df87d4f761b4"></a>
### `DEMO/environment/demo_environment/private/producer.py`

Provenance : environnement. Empreinte : `6d115f6484e4067953158a65dd04833705a7df21a755072329f3822b03e83eaf`.

Imports locaux : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061).

Appels via imports résolus : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061).

<a id="script-e57dcda97d8d9912"></a>
### `DEMO/environment/demo_environment/private/world.py`

Provenance : environnement. Empreinte : `12033051c6ccff67051db74db50ff739b7a6560db1e4b609fd88e3edd7396abb`.

Imports locaux : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061)<br>[DEMO/environment/demo_environment/private/producer.py](#script-fa80df87d4f761b4)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

Appels via imports résolus : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061)<br>[DEMO/environment/demo_environment/private/producer.py](#script-fa80df87d4f761b4)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f).

<a id="script-8255672ec187c059"></a>
### `DEMO/environment/demo_environment/qualify.py`

Provenance : environnement. Empreinte : `bd106ad3e564aa396b2542833ece20e98912926e077d5a4d1d1bfaad7cf828f8`.

Imports locaux : [DEMO/environment/demo_environment/api.py](#script-9ae3dab8ace21462)<br>[DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/audit_visible.py](#script-c35993f14fba2625)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/private/delivery.py](#script-82f028fe9e8be84d)<br>[DEMO/environment/demo_environment/private/index_benchmark.py](#script-2ec75779933b4419)<br>[DEMO/environment/demo_environment/private/oracles.py](#script-6e04905e30778e94)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Appels via imports résolus : [DEMO/environment/demo_environment/api.py](#script-9ae3dab8ace21462)<br>[DEMO/environment/demo_environment/database.py](#script-fc54f4fe3b9323a1)<br>[DEMO/environment/demo_environment/metadata.py](#script-c760bc2ec6158c77)<br>[DEMO/environment/demo_environment/pipeline.py](#script-a961db0136fc628d)<br>[DEMO/environment/demo_environment/private/audit_visible.py](#script-c35993f14fba2625)<br>[DEMO/environment/demo_environment/private/control.py](#script-f554a10d1b945b78)<br>[DEMO/environment/demo_environment/private/delivery.py](#script-82f028fe9e8be84d)<br>[DEMO/environment/demo_environment/private/index_benchmark.py](#script-2ec75779933b4419)<br>[DEMO/environment/demo_environment/private/oracles.py](#script-6e04905e30778e94)<br>[DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 86), `subprocess.run` (ligne 140), `subprocess.run` (ligne 142), `socket.socket` (ligne 150), `subprocess.run` (ligne 218).

<a id="script-c0673f6bf6105a0f"></a>
### `DEMO/environment/demo_environment/settings.py`

Provenance : environnement. Empreinte : `fb24e2cb480e25fe959f04d36d9fb2d163768aee2a7b469e786af8e3852d3351`.

Imports locaux : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061).

Appels via imports résolus : [DEMO/environment/demo_environment/calendar.py](#script-657df863127f8061).

<a id="script-0b9d58ab6eb81d73"></a>
### `DEMO/environment/demo_environment/telemetry.py`

Provenance : environnement. Empreinte : `561c456123bf27cc4bf615e2f46f6a03915145295a5fd6d6386cba5be214093b`.

Imports locaux : —.

<a id="script-8ea63f2931a5085b"></a>
### `DEMO/environment/demo_environment/transform.py`

Provenance : environnement. Empreinte : `482551f80e123815172c7966caf5fb1c7458f0efb1812f952c337a4a4cbfb854`.

Imports locaux : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Appels via imports résolus : [DEMO/environment/demo_environment/settings.py](#script-c0673f6bf6105a0f)<br>[DEMO/environment/demo_environment/telemetry.py](#script-0b9d58ab6eb81d73).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 34).

<a id="script-359b055df0ef74ce"></a>
### `DEMO/environment/semantic/export_metadata.py`

Provenance : environnement. Empreinte : `3e1187331233d7f74c87fc42180e0cd676242865e4879c136546d6907c5fbd8f`.

Imports locaux : —.

<a id="script-3806fc3cfd12d3ac"></a>
### `DEMO/health.bsh`

Provenance : environnement. Empreinte : `a952a8109b8083d5d89e5ff135f27e02c28eebc5173522753b32b5a30632ba9b`.

Imports locaux : —.

<a id="script-5ef4063a5a015ee6"></a>
### `DEMO/install-from-git.ps1`

Provenance : environnement. Empreinte : `4a67ee9464928b1a83ca228a489d416ef0531dc9ac93bf2d154f59ccae0141cf`.

Imports locaux : —.

<a id="script-6924ba02aaf4c7ec"></a>
### `DEMO/install.bsh`

Provenance : environnement. Empreinte : `30244498dc1864035a8669c99941ba655247b638f91b3ff5c177d0ea42db2f92`.

Imports locaux : —.

<a id="script-870fa1bcd2232077"></a>
### `DEMO/install.ps1`

Provenance : environnement. Empreinte : `8471d191969228d96655486e4a5a8cf73d8a16d8624fbcae7abbcc53acf7680f`.

Imports locaux : —.

<a id="script-86a19e165093b15b"></a>
### `DEMO/install.py`

Provenance : environnement. Empreinte : `6c099e614349e4ae3652b0d51f027d1168d65e537476dac5fcfbd68c5a631148`.

Imports locaux : —.

<a id="script-ef007fb2acb3decf"></a>
### `DEMO/launch-desktop.ps1`

Provenance : environnement. Empreinte : `4dc44652f32b51fdf2ef6a3c85412ffaa5a9be2ef92efed7c1e4035e8395eb31`.

Imports locaux : —.

<a id="script-9fe17c86db5966e8"></a>
### `DEMO/reset-conversations.bsh`

Provenance : environnement. Empreinte : `7b52ab12d68b0839cc18275ec19c1410d0aaa2b660f7fc39fb62cfd0bc940158`.

Imports locaux : —.

<a id="script-e0142a135948603e"></a>
### `DEMO/rollback.bsh`

Provenance : environnement. Empreinte : `ed9fb0660ef2da341dbb7fa5e5188c4e1dbc6a9df7f61501b28e9a19aeee2006`.

Imports locaux : —.

<a id="script-5e15da95e407ce49"></a>
### `DEMO/start.bsh`

Provenance : environnement. Empreinte : `91675804dd2459873e9a027cbec7e6225d4bf19427d55b779c5d4cb29444a647`.

Imports locaux : —.

<a id="script-a7381e96d723333f"></a>
### `DEMO/status.bsh`

Provenance : environnement. Empreinte : `bcf85be497eb0eedfcf6511a608982718f8d707365a8e13e1c2cb3d88cc21e44`.

Imports locaux : —.

<a id="script-62be0c575ac0fe8c"></a>
### `DEMO/stop.bsh`

Provenance : environnement. Empreinte : `3c2dac0a369713bf032d08ef1ad0f7410e94c62a670d48bbaebb4169fe202648`.

Imports locaux : —.

## Racine

<a id="script-76ed074a9305c040"></a>
### `Makefile`

Provenance : opérateur. Empreinte : `3b62ad2b294f8847e24e8380fd33adc82c661097e7911e4b21c3f9b4a2ecbdc0`.

Imports locaux : —.

## apps/console/apps

<a id="script-a0f7643fb7e1a1a0"></a>
### `apps/console/apps/desktop/src/harness-mode/main.ts`

Provenance : produit. Empreinte : `018e57241fa6314c3b598eb3eee7be4acd3b48cd169460da6c9247869d8d8328`.

Imports locaux : [apps/console/packages/harness-mode/desktop-demo-state.ts](#script-506c01042889ba93)<br>[apps/console/packages/harness-mode/desktop-policy.ts](#script-86d56eb7c1fb1e80).

<a id="script-ab852b5f21f36351"></a>
### `apps/console/apps/desktop/src/harness-mode/preload.ts`

Provenance : produit. Empreinte : `fb9e6737ee1db7e7b8b944625fb83eed218017617ddcef0f5a7a894912b82bc3`.

Imports locaux : —.

<a id="script-32f463e3448785bf"></a>
### `apps/console/apps/web/src/components/ChatMarkdown.tsx`

Provenance : T3 adapté. Empreinte : `c94d8085dca189df91464809b86e4fe1010f50a77cda2af7e1cdfa86bb3d4e65`.

Imports locaux : [apps/console/apps/web/src/components/chat/MarkdownCodeBlock.logic.ts](#script-91dc5ab91f8e12a3)<br>[apps/console/apps/web/src/components/chat/MarkdownCodeBlock.tsx](#script-ad11ca80ea83e4d1)<br>[apps/console/apps/web/src/components/chat/MarkdownMermaidCodeBlock.tsx](#script-750a8663cfcb1a96)<br>[apps/console/apps/web/src/components/chat/MarkdownTable.tsx](#script-d53f29b68f141801)<br>[apps/console/apps/web/src/components/chat/markdownRenderer.ts](#script-0b37923a84bccd85)<br>[apps/console/apps/web/src/components/chat/markdownStreamBlocks.ts](#script-d732dfd7de5cd714)<br>[apps/console/apps/web/src/harness-mode/DiagramViewer.tsx](#script-4ca4fddba758671b)<br>[apps/console/apps/web/src/lib/utils.ts](#script-9dbb1fba4ea16386)<br>[apps/console/apps/web/src/markdown-clipboard.ts](#script-9c0daadc287323ad)<br>[apps/console/packages/harness-mode/document-links.ts](#script-376b5d02812ed858)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653)<br>[apps/console/packages/shared/src/markdownPipeline.ts](#script-26fc496c20de1a31).

<a id="script-ee5b7664d57e9994"></a>
### `apps/console/apps/web/src/components/ChatView.tsx`

Provenance : T3 adapté. Empreinte : `9dc8054066c95a9f44b5790ffe86dcacd80fab1a194d18a951e575a93e8377ca`.

Imports locaux : [apps/console/apps/web/src/components/chat/ChatComposer.tsx](#script-ad38adf61c7fa5a5)<br>[apps/console/apps/web/src/components/chat/MessagesTimeline.tsx](#script-8c044d8ed0401c5e)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-a669f4e76e0e6636"></a>
### `apps/console/apps/web/src/components/CommandPalette.tsx`

Provenance : T3 adapté. Empreinte : `2a46cad16f285bb0d5e323bc866b19192dc173d8ba88f61f81d3a04e18341780`.

Imports locaux : [apps/console/apps/web/src/components/CommandPaletteContent.tsx](#script-04caeea7dc7921b6)<br>[apps/console/apps/web/src/components/ui/command.tsx](#script-d9c5d9a83dba527a).

<a id="script-04caeea7dc7921b6"></a>
### `apps/console/apps/web/src/components/CommandPaletteContent.tsx`

Provenance : T3 conservé. Empreinte : `8bbea48d4e15329ee8f5251b54f55017fdfe47c84dbc4fcefe2512915bc3a0b8`.

Imports locaux : [apps/console/apps/web/src/components/ui/command.tsx](#script-d9c5d9a83dba527a)<br>[apps/console/apps/web/src/components/ui/kbd.tsx](#script-88bed53f334ec8df).

<a id="script-fd857e80a0abba54"></a>
### `apps/console/apps/web/src/components/ComposerPromptEditorTiptap.tsx`

Provenance : T3 adapté. Empreinte : `239423611735024143dcd9d2aec2733c3da751dfcb466bef4a5ff85ac5100baf`.

Imports locaux : [apps/console/apps/web/src/lib/utils.ts](#script-9dbb1fba4ea16386)<br>[apps/console/packages/harness-mode/document-mentions.ts](#script-b1baedbb34f75fe1)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-204e593d4c368bf3"></a>
### `apps/console/apps/web/src/components/MorphIcon.tsx`

Provenance : T3 conservé. Empreinte : `064e9a6fc68000087dceb683f19843d6deba834b3dbe67eba9fde8c2de5493eb`.

Imports locaux : —.

<a id="script-767b62e2c9d3903b"></a>
### `apps/console/apps/web/src/components/RenderErrorBoundary.tsx`

Provenance : T3 conservé. Empreinte : `c77a5677c3e8526f0979a0e37ec8b10138a9f18b1a50b3d0dde16beb94486bb4`.

Imports locaux : —.

<a id="script-ad38adf61c7fa5a5"></a>
### `apps/console/apps/web/src/components/chat/ChatComposer.tsx`

Provenance : T3 adapté. Empreinte : `c149d984e11808318ae2eadf75aca92cb0a04ec2a1495981110f99c50414b6de`.

Imports locaux : [apps/console/apps/web/src/components/ComposerPromptEditorTiptap.tsx](#script-fd857e80a0abba54)<br>[apps/console/apps/web/src/components/chat/ComposerModelEffort.tsx](#script-199739d24f83b9b1)<br>[apps/console/apps/web/src/components/chat/ComposerSurface.tsx](#script-72bee6102b06b8f1)<br>[apps/console/apps/web/src/components/chat/ContextMeter.tsx](#script-3ee007015c941882)<br>[apps/console/apps/web/src/components/chat/ProviderModelPicker.tsx](#script-ba4c77deb6135d92)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-199739d24f83b9b1"></a>
### `apps/console/apps/web/src/components/chat/ComposerModelEffort.tsx`

Provenance : T3 adapté. Empreinte : `e6c50ce47917cf9b1479f6e47e0f275b494d1e0ecdce4cd6dbc33e78df2e8800`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/menu.tsx](#script-fc10771c4ab83e93)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/model-catalog.ts](#script-e6be6764762f94d4)<br>[apps/console/packages/harness-mode/model-choice.ts](#script-9ecf13c47b65e37d).

<a id="script-72bee6102b06b8f1"></a>
### `apps/console/apps/web/src/components/chat/ComposerSurface.tsx`

Provenance : T3 conservé. Empreinte : `b755fdd199464310b49313c59837d546e1af3af281afe0dd0636fc25db15a0be`.

Imports locaux : —.

<a id="script-3ee007015c941882"></a>
### `apps/console/apps/web/src/components/chat/ContextMeter.tsx`

Provenance : produit. Empreinte : `41e7c9b8630be1e104214d9d99c6b808c920e2bdc63d0b612f3c4772a5a05c43`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/popover.tsx](#script-4641c42dfb121e7e)<br>[apps/console/packages/harness-mode/context-meter.ts](#script-e7fcae7fd39728bb)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-91dc5ab91f8e12a3"></a>
### `apps/console/apps/web/src/components/chat/MarkdownCodeBlock.logic.ts`

Provenance : T3 adapté. Empreinte : `cb4a2e5dcb9dfd4b4c8fdc64665313014298e79274f17f0828c2383e6457eaec`.

Imports locaux : —.

<a id="script-ad11ca80ea83e4d1"></a>
### `apps/console/apps/web/src/components/chat/MarkdownCodeBlock.tsx`

Provenance : T3 adapté. Empreinte : `af2a4a73aee10e07df67278682c1ff943004941415f8305c676bc8292c6a3474`.

Imports locaux : [apps/console/apps/web/src/components/chat/syntaxHighlighter.ts](#script-d9f063f5163de335)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/hooks/useCopyToClipboard.ts](#script-2b43ca81134c6282)<br>[apps/console/apps/web/src/lib/utils.ts](#script-9dbb1fba4ea16386).

<a id="script-750a8663cfcb1a96"></a>
### `apps/console/apps/web/src/components/chat/MarkdownMermaidCodeBlock.tsx`

Provenance : T3 adapté. Empreinte : `cb6842c296f66b251424e802191338cf722555510f6faa049bfaa0941530d161`.

Imports locaux : [apps/console/apps/web/src/components/RenderErrorBoundary.tsx](#script-767b62e2c9d3903b)<br>[apps/console/apps/web/src/components/chat/MarkdownCodeBlock.tsx](#script-ad11ca80ea83e4d1)<br>[apps/console/apps/web/src/components/chat/MermaidDiagram.tsx](#script-e765c6d43389e01c)<br>[apps/console/apps/web/src/components/chat/markdownFindContext.ts](#script-4c3e6eb147ab295e)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/tooltip.tsx](#script-699d925b89c3c740).

<a id="script-d53f29b68f141801"></a>
### `apps/console/apps/web/src/components/chat/MarkdownTable.tsx`

Provenance : T3 adapté. Empreinte : `7e506514bdc45d7eb119bb75a7331106e26751b3aa79d81dafcac2c88263e2cf`.

Imports locaux : [apps/console/apps/web/src/components/MorphIcon.tsx](#script-204e593d4c368bf3)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/menu.tsx](#script-fc10771c4ab83e93)<br>[apps/console/apps/web/src/components/ui/scroll-area.tsx](#script-48003741d0a0841f)<br>[apps/console/apps/web/src/components/ui/tooltip.tsx](#script-699d925b89c3c740)<br>[apps/console/apps/web/src/hooks/useCopyToClipboard.ts](#script-2b43ca81134c6282)<br>[apps/console/apps/web/src/markdown-clipboard.ts](#script-9c0daadc287323ad).

<a id="script-e765c6d43389e01c"></a>
### `apps/console/apps/web/src/components/chat/MermaidDiagram.tsx`

Provenance : T3 adapté. Empreinte : `b1e924c1c6c1b9d9af1fdfa5bbd9f77e41c2225e9129214e08f3586cbc987bab`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/markdown-clipboard.ts](#script-9c0daadc287323ad).

<a id="script-8c044d8ed0401c5e"></a>
### `apps/console/apps/web/src/components/chat/MessagesTimeline.tsx`

Provenance : T3 adapté. Empreinte : `a9f3ccb128c13539d23ba4f2508af7db6d591666dcde33a7d8718333926c9851`.

Imports locaux : [apps/console/apps/web/src/components/ChatMarkdown.tsx](#script-32f463e3448785bf)<br>[apps/console/apps/web/src/components/chat/WorkLog.tsx](#script-b0e4a015aa3ccc8d)<br>[apps/console/apps/web/src/components/harness/ConversationArtifacts.tsx](#script-ab05782c8fa502d6)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/hooks/useCopyToClipboard.ts](#script-2b43ca81134c6282)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/document-links.ts](#script-376b5d02812ed858)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801)<br>[apps/console/packages/harness-mode/object-references.ts](#script-2734432b5c6fa213)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653)<br>[apps/console/packages/harness-mode/timeline.ts](#script-7248677909006fbc).

<a id="script-ba4c77deb6135d92"></a>
### `apps/console/apps/web/src/components/chat/ProviderModelPicker.tsx`

Provenance : T3 adapté. Empreinte : `bc61a5fe01230297cf5c0e0ea7c0015c8e616347a9a9bec3f43ee213b0d7700f`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/menu.tsx](#script-fc10771c4ab83e93)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/model-catalog.ts](#script-e6be6764762f94d4)<br>[apps/console/packages/harness-mode/model-choice.ts](#script-9ecf13c47b65e37d).

<a id="script-b0e4a015aa3ccc8d"></a>
### `apps/console/apps/web/src/components/chat/WorkLog.tsx`

Provenance : T3 conservé. Empreinte : `3e88c0968a662b113269f9a96c8ff38f5e56b03071ead6fb10ead18144a14083`.

Imports locaux : [apps/console/apps/web/src/lib/utils.ts](#script-9dbb1fba4ea16386).

<a id="script-cc1065d397ad1be0"></a>
### `apps/console/apps/web/src/components/chat/ZoomableImage.tsx`

Provenance : T3 adapté. Empreinte : `b1d37c5bd5af7aa9b344577e98deec8948ca29e05ff229776229f484e6cae87a`.

Imports locaux : —.

<a id="script-4c3e6eb147ab295e"></a>
### `apps/console/apps/web/src/components/chat/markdownFindContext.ts`

Provenance : T3 conservé. Empreinte : `df0e5f83e140af66b640565b77beac444a2d853996eff06763a6419b3106beb8`.

Imports locaux : —.

<a id="script-0b37923a84bccd85"></a>
### `apps/console/apps/web/src/components/chat/markdownRenderer.ts`

Provenance : T3 conservé. Empreinte : `e9e6e9295a77b08b980820cf7f71ce0418b9ff50624de828603b8405872c1055`.

Imports locaux : [apps/console/apps/web/src/components/chat/markdownSyntaxGates.ts](#script-c3f64bfe052275cc).

<a id="script-d732dfd7de5cd714"></a>
### `apps/console/apps/web/src/components/chat/markdownStreamBlocks.ts`

Provenance : T3 conservé. Empreinte : `c549a11e2330560d10657f529e7ad1f7e8d7eb926157775d5edc27112d07dbe4`.

Imports locaux : —.

<a id="script-c3f64bfe052275cc"></a>
### `apps/console/apps/web/src/components/chat/markdownSyntaxGates.ts`

Provenance : T3 conservé. Empreinte : `2af97f43333143cb2fc0f7e310372a539e58621a622a85ee380a015b083b88d7`.

Imports locaux : —.

<a id="script-d9f063f5163de335"></a>
### `apps/console/apps/web/src/components/chat/syntaxHighlighter.ts`

Provenance : produit. Empreinte : `ff8994690daa5cc810686070c79d6bd061d3e59217fe6d20b021e4c3cc934767`.

Imports locaux : —.

<a id="script-a32690236f631ffd"></a>
### `apps/console/apps/web/src/components/harness/AccountPanel.tsx`

Provenance : produit. Empreinte : `43709ec5e7fc1e498347b0e76e502a565aac896edaa18b74f739ef88f3b3140a`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-8af62f4f233b1ac7"></a>
### `apps/console/apps/web/src/components/harness/AdminPage.tsx`

Provenance : produit. Empreinte : `360ccd00048c398cf5b6701649ccd07d30a774277c8042040fdaa08699f88639`.

Imports locaux : [apps/console/apps/web/src/components/harness/LocalAccountsPanel.tsx](#script-25ec9c54d343f50e)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/admin.ts](#script-3c43c80225097741)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf).

<a id="script-9d793c3f7d4ee826"></a>
### `apps/console/apps/web/src/components/harness/CollaborationPanel.tsx`

Provenance : produit. Empreinte : `7c32fc9aafe0faae5f422484e2007edadf4ae1fd298822c53dfaa8fe7f6540d9`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-ab05782c8fa502d6"></a>
### `apps/console/apps/web/src/components/harness/ConversationArtifacts.tsx`

Provenance : produit. Empreinte : `d5c08f8b16cfb474f6af993ae18383cde8c0d9d61f17a569d52e9812fc6cce68`.

Imports locaux : [apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-3d65a8b7ad585e23"></a>
### `apps/console/apps/web/src/components/harness/ConversationSidebar.tsx`

Provenance : produit. Empreinte : `eb2f55fa5f2d9db3c9aebf7afc3f6e5541fe22a05090a3e05dff9289bdf2283f`.

Imports locaux : [apps/console/apps/web/src/components/harness/ProductBrand.tsx](#script-79da4315d43052e2)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/menu.tsx](#script-fc10771c4ab83e93)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-8a9d93eaad4b464c"></a>
### `apps/console/apps/web/src/components/harness/DocumentsPanel.tsx`

Provenance : produit. Empreinte : `12c9056645f7e290e63c7171a202068178398d79d9ce312adf114d9d32de5d32`.

Imports locaux : [apps/console/apps/web/src/components/harness/ConversationArtifacts.tsx](#script-ab05782c8fa502d6)<br>[apps/console/apps/web/src/components/harness/useConversationDocuments.ts](#script-634dc00ee5a520ca)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/document-mentions.ts](#script-b1baedbb34f75fe1)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-58150f0a4705bdd7"></a>
### `apps/console/apps/web/src/components/harness/HubPage.tsx`

Provenance : produit. Empreinte : `c18b37c480aab792554cadf3f9237130d1de48eb943afc347ac4fb0131f80fa8`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-ca961f5e5c56b7cc"></a>
### `apps/console/apps/web/src/components/harness/KnowledgePanel.tsx`

Provenance : produit. Empreinte : `efce1ff4e443f3b8b651e232d4ebdc8b66d3029c3018eb4e08e52572952308b7`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/knowledge.ts](#script-1e169156c1f82777)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653).

<a id="script-25ec9c54d343f50e"></a>
### `apps/console/apps/web/src/components/harness/LocalAccountsPanel.tsx`

Provenance : produit. Empreinte : `98c5ed51bdfb5120cfa1479fcb8f587c3349086c87e42b0e27fe3ceec0c8fd14`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/admin.ts](#script-3c43c80225097741)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf).

<a id="script-fba6e6b2f206ac0a"></a>
### `apps/console/apps/web/src/components/harness/LoginPanel.tsx`

Provenance : produit. Empreinte : `c55a3da190a5a577cac11907c0debd8644de7cf96624760e4e6ee548cc02032f`.

Imports locaux : [apps/console/apps/web/src/components/harness/ProductBrand.tsx](#script-79da4315d43052e2)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-ef401fe3d491b9dc"></a>
### `apps/console/apps/web/src/components/harness/ObjectInspector.tsx`

Provenance : produit. Empreinte : `d39e5f586ff77f54089774cd869287b98b5cc4f710423f003b4aa87aaaf8bead`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/object-references.ts](#script-2734432b5c6fa213)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653).

<a id="script-79da4315d43052e2"></a>
### `apps/console/apps/web/src/components/harness/ProductBrand.tsx`

Provenance : produit. Empreinte : `30bb055e87b95944c09cdd0be4d42720a07f87febc98f7cda19d336c188f4277`.

Imports locaux : —.

<a id="script-634dc00ee5a520ca"></a>
### `apps/console/apps/web/src/components/harness/useConversationDocuments.ts`

Provenance : produit. Empreinte : `d3373f66be453a2be26f555817e9c1527b6e01dd3a1c52e24e920e433ecd444f`.

Imports locaux : [apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-631f480ba1118546"></a>
### `apps/console/apps/web/src/components/ui/autocomplete.tsx`

Provenance : T3 conservé. Empreinte : `71c9e2a414469f2f628f072ddbaa727b39d19c43833c234978022a89aae880c5`.

Imports locaux : —.

<a id="script-90edc6067764bd96"></a>
### `apps/console/apps/web/src/components/ui/badge.tsx`

Provenance : T3 conservé. Empreinte : `c73b0e5d1a54885d702ff193248e943a3424abd6285166d63d942c19d5dba03e`.

Imports locaux : —.

<a id="script-9d32a6d2df78cebe"></a>
### `apps/console/apps/web/src/components/ui/button.tsx`

Provenance : T3 conservé. Empreinte : `c3c48c2aed5e91cfb8a69bccdc7b95e2cf4e984e4383a1182ac8dcda3abc83e8`.

Imports locaux : —.

<a id="script-af4edf016c3e0913"></a>
### `apps/console/apps/web/src/components/ui/closing-positioner.tsx`

Provenance : T3 conservé. Empreinte : `dd15747bb5e8d5abd33fac0ee8aa8267a98e8bba259563c78e210f1452aa7917`.

Imports locaux : —.

<a id="script-d9c5d9a83dba527a"></a>
### `apps/console/apps/web/src/components/ui/command.tsx`

Provenance : T3 conservé. Empreinte : `29e5917b8b4b0b75dee6bb20b768d0801bc58d1eb05deab1191d70cc3d578288`.

Imports locaux : —.

<a id="script-544792d441ec4c4e"></a>
### `apps/console/apps/web/src/components/ui/dialog-styles.ts`

Provenance : T3 conservé. Empreinte : `e0e987bd3bcf354286d0323db8a448d1953fce676c2503ee3d6c02dfd0a82fbb`.

Imports locaux : —.

<a id="script-5721a2a5590dbb22"></a>
### `apps/console/apps/web/src/components/ui/dialog.tsx`

Provenance : T3 conservé. Empreinte : `2a2a9983d413aa27d3f78795b3521b825682fa244e6935c7bf0dc56c669b7336`.

Imports locaux : —.

<a id="script-30ddddd9840fd2c9"></a>
### `apps/console/apps/web/src/components/ui/input.tsx`

Provenance : T3 conservé. Empreinte : `6dc3d407a0b2d1c027a64e47eb9d9ed92f44aeb0a3aaff88d1fc1747054256a7`.

Imports locaux : —.

<a id="script-88bed53f334ec8df"></a>
### `apps/console/apps/web/src/components/ui/kbd.tsx`

Provenance : T3 conservé. Empreinte : `dfa45cc3e57686fd0e650fd59c9d1c7cb3d59daf3da3152792981fe9a353cec3`.

Imports locaux : —.

<a id="script-fc10771c4ab83e93"></a>
### `apps/console/apps/web/src/components/ui/menu.tsx`

Provenance : T3 conservé. Empreinte : `8ce67cda60850b4789d35b904d0be55dac5a2186841f53f3601ad0f4225db0c1`.

Imports locaux : [apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/closing-positioner.tsx](#script-af4edf016c3e0913)<br>[apps/console/apps/web/src/components/ui/input.tsx](#script-30ddddd9840fd2c9)<br>[apps/console/apps/web/src/components/ui/spinner.tsx](#script-99c536ff61eb9258).

<a id="script-4641c42dfb121e7e"></a>
### `apps/console/apps/web/src/components/ui/popover.tsx`

Provenance : T3 conservé. Empreinte : `9fa15e2a6a4c7d2fe776cfa4d15285fa74fe793472903d13c417a61820f31cdc`.

Imports locaux : [apps/console/apps/web/src/components/ui/closing-positioner.tsx](#script-af4edf016c3e0913).

<a id="script-48003741d0a0841f"></a>
### `apps/console/apps/web/src/components/ui/scroll-area.tsx`

Provenance : T3 conservé. Empreinte : `f063524e4ecb9846fe2d968ded53c1e04cfa87349d87e31f8591653a43e9db45`.

Imports locaux : —.

<a id="script-99c536ff61eb9258"></a>
### `apps/console/apps/web/src/components/ui/spinner.tsx`

Provenance : T3 conservé. Empreinte : `3998104c2839197c5246bc3a54adeec985fb827eb02a5e6fd1504dcacbe0087c`.

Imports locaux : —.

<a id="script-699d925b89c3c740"></a>
### `apps/console/apps/web/src/components/ui/tooltip.tsx`

Provenance : T3 adapté. Empreinte : `5befe131439d8b532a1da56b319e426d1c066ba59a4e2308a1ae7e24611c80e1`.

Imports locaux : —.

<a id="script-4ca4fddba758671b"></a>
### `apps/console/apps/web/src/harness-mode/DiagramViewer.tsx`

Provenance : produit. Empreinte : `fe576c90803d2e602cbf7df67f21e38ecd3694ceaa8f88d66cb7a97d7faf4f13`.

Imports locaux : [apps/console/apps/web/src/components/chat/ZoomableImage.tsx](#script-cc1065d397ad1be0).

<a id="script-2a755289d9099efa"></a>
### `apps/console/apps/web/src/harness-mode/TaskFailures.tsx`

Provenance : produit. Empreinte : `cb3201f247a27a0c2d3cc25147b5e7501fa108a3449c358f6a8f67497d0f26dd`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653).

<a id="script-a72c0e14266b782e"></a>
### `apps/console/apps/web/src/harness-mode/dialogs.tsx`

Provenance : produit. Empreinte : `344f6ec2de17223b39f70a9d5e7006e7cee41f4d58e9fe158e40769dba0877c9`.

Imports locaux : [apps/console/apps/web/src/components/chat/ComposerModelEffort.tsx](#script-199739d24f83b9b1)<br>[apps/console/apps/web/src/components/chat/ProviderModelPicker.tsx](#script-ba4c77deb6135d92)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/apps/web/src/harness-mode/service.ts](#script-2a6692c441e11e60)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/connections.ts](#script-d4479737d86c3f99)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/model-catalog.ts](#script-e6be6764762f94d4)<br>[apps/console/packages/harness-mode/model-choice.ts](#script-9ecf13c47b65e37d)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653).

<a id="script-a3d3154627a3732a"></a>
### `apps/console/apps/web/src/harness-mode/index.tsx`

Provenance : produit. Empreinte : `340b77601634406dd819ccca4ee67855e3b1f4ba4e05c0cd3bf35504c2aff6bf`.

Imports locaux : [apps/console/apps/web/src/components/ChatView.tsx](#script-ee5b7664d57e9994)<br>[apps/console/apps/web/src/components/CommandPalette.tsx](#script-a669f4e76e0e6636)<br>[apps/console/apps/web/src/components/harness/AccountPanel.tsx](#script-a32690236f631ffd)<br>[apps/console/apps/web/src/components/harness/AdminPage.tsx](#script-8af62f4f233b1ac7)<br>[apps/console/apps/web/src/components/harness/CollaborationPanel.tsx](#script-9d793c3f7d4ee826)<br>[apps/console/apps/web/src/components/harness/ConversationArtifacts.tsx](#script-ab05782c8fa502d6)<br>[apps/console/apps/web/src/components/harness/ConversationSidebar.tsx](#script-3d65a8b7ad585e23)<br>[apps/console/apps/web/src/components/harness/DocumentsPanel.tsx](#script-8a9d93eaad4b464c)<br>[apps/console/apps/web/src/components/harness/HubPage.tsx](#script-58150f0a4705bdd7)<br>[apps/console/apps/web/src/components/harness/KnowledgePanel.tsx](#script-ca961f5e5c56b7cc)<br>[apps/console/apps/web/src/components/harness/LoginPanel.tsx](#script-fba6e6b2f206ac0a)<br>[apps/console/apps/web/src/components/harness/ObjectInspector.tsx](#script-ef401fe3d491b9dc)<br>[apps/console/apps/web/src/components/harness/ProductBrand.tsx](#script-79da4315d43052e2)<br>[apps/console/apps/web/src/components/harness/useConversationDocuments.ts](#script-634dc00ee5a520ca)<br>[apps/console/apps/web/src/components/ui/badge.tsx](#script-90edc6067764bd96)<br>[apps/console/apps/web/src/components/ui/button.tsx](#script-9d32a6d2df78cebe)<br>[apps/console/apps/web/src/components/ui/dialog.tsx](#script-5721a2a5590dbb22)<br>[apps/console/apps/web/src/components/ui/menu.tsx](#script-fc10771c4ab83e93)<br>[apps/console/apps/web/src/components/ui/tooltip.tsx](#script-699d925b89c3c740)<br>[apps/console/apps/web/src/harness-mode/TaskFailures.tsx](#script-2a755289d9099efa)<br>[apps/console/apps/web/src/harness-mode/dialogs.tsx](#script-a72c0e14266b782e)<br>[apps/console/apps/web/src/harness-mode/service.ts](#script-2a6692c441e11e60)<br>[apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/connections.ts](#script-d4479737d86c3f99)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/document-mentions.ts](#script-b1baedbb34f75fe1)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801)<br>[apps/console/packages/harness-mode/identity.ts](#script-c118b71ec5d9720b)<br>[apps/console/packages/harness-mode/knowledge.ts](#script-1e169156c1f82777)<br>[apps/console/packages/harness-mode/model-catalog.ts](#script-e6be6764762f94d4)<br>[apps/console/packages/harness-mode/model-choice.ts](#script-9ecf13c47b65e37d)<br>[apps/console/packages/harness-mode/navigation.ts](#script-ef533e695052618c)<br>[apps/console/packages/harness-mode/object-references.ts](#script-2734432b5c6fa213)<br>[apps/console/packages/harness-mode/permissions.ts](#script-075156a85d053cd8)<br>[apps/console/packages/harness-mode/presentation.ts](#script-dbb421d6cdb21653)<br>[apps/console/packages/harness-mode/sessions.ts](#script-d5b16f1745a5db16)<br>[apps/console/packages/harness-mode/stream-recovery.ts](#script-35e944293831c6d3).

<a id="script-2a6692c441e11e60"></a>
### `apps/console/apps/web/src/harness-mode/service.ts`

Provenance : produit. Empreinte : `832e548b3400b5696dffdf49167a7987c51ac998019d524ae5ada3fa8bf1bf26`.

Imports locaux : [apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf).

<a id="script-2b43ca81134c6282"></a>
### `apps/console/apps/web/src/hooks/useCopyToClipboard.ts`

Provenance : T3 adapté. Empreinte : `1a42683d8b2e6df689f881b9135cc6677659217eb3d3ea7a9fc90a098ceb9e92`.

Imports locaux : —.

<a id="script-9dbb1fba4ea16386"></a>
### `apps/console/apps/web/src/lib/utils.ts`

Provenance : T3 adapté. Empreinte : `2418a849ee3bebeb39863d7151511b7a7d2c4b9f495c10e44ee5f36c2ec5c4f7`.

Imports locaux : —.

<a id="script-682f26eb048a1f11"></a>
### `apps/console/apps/web/src/lib/visibleAnimation.ts`

Provenance : T3 conservé. Empreinte : `6d48ffad8cee4c4d43310c2fa719b413860d99c9f79c9151e56e562a303d42ae`.

Imports locaux : —.

<a id="script-9c0daadc287323ad"></a>
### `apps/console/apps/web/src/markdown-clipboard.ts`

Provenance : T3 conservé. Empreinte : `9e547ddc0dfa18c49448528099bb0916d966c936fa3a6db84c739fab97bb2f7c`.

Imports locaux : —.

## apps/console/packages

<a id="script-5bcce3608c5aa0ee"></a>
### `apps/console/packages/harness-mode/accounts.ts`

Provenance : produit. Empreinte : `425fe58eb8c05e6286550b905e501b44537f2884a098bdc920fcd33e3544a18f`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-3c43c80225097741"></a>
### `apps/console/packages/harness-mode/admin.ts`

Provenance : produit. Empreinte : `eb8fe17eeaa32da8f2d90fc32ac286b4178c67cffb823b7ddd5d2755c6f4960e`.

Imports locaux : —.

<a id="script-40f7a7d8e735fbe6"></a>
### `apps/console/packages/harness-mode/build-boundary.ts`

Provenance : produit. Empreinte : `2b24c25114c8450eea65ed02024e9d2d5a8c70667089220a69693a9dcfa2ae37`.

Imports locaux : —.

<a id="script-c9fab53ffea05bbf"></a>
### `apps/console/packages/harness-mode/client.ts`

Provenance : produit. Empreinte : `43787c52c434b7addc6616a3e8eb8fb15ee6821c80a32d4acf62890fc69ec6d8`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-d4479737d86c3f99"></a>
### `apps/console/packages/harness-mode/connections.ts`

Provenance : produit. Empreinte : `48964a88c6f449c6413e79687dbb206224f11490f7a1456e39869b15bb61b348`.

Imports locaux : [apps/console/packages/harness-mode/accounts.ts](#script-5bcce3608c5aa0ee)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-e7fcae7fd39728bb"></a>
### `apps/console/packages/harness-mode/context-meter.ts`

Provenance : produit. Empreinte : `6e9b9c49bc5e7c1478351f0f7d4cc325a6c602cc733da315b53275e774555359`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-3852574780eb527e"></a>
### `apps/console/packages/harness-mode/contracts.ts`

Provenance : produit. Empreinte : `604ebf45a548f3ca1bbda40f5bd00de5973c705ca9e605039bc2d089a22110a0`.

Imports locaux : [apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-506c01042889ba93"></a>
### `apps/console/packages/harness-mode/desktop-demo-state.ts`

Provenance : produit. Empreinte : `82fa7c76640d15354114c053c337544df05e770d58d0462839668d11505a1f00`.

Imports locaux : —.

<a id="script-86d56eb7c1fb1e80"></a>
### `apps/console/packages/harness-mode/desktop-policy.ts`

Provenance : produit. Empreinte : `af3f984dc132adaaa89edb3374f5102c1f3ca198b3c98cca03ca63b68dc05b43`.

Imports locaux : —.

<a id="script-376b5d02812ed858"></a>
### `apps/console/packages/harness-mode/document-links.ts`

Provenance : produit. Empreinte : `6fbe862ba650e7030f74f066e3e6c80f39eb769490283d1c4fdd61e487809f9d`.

Imports locaux : [apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-b1baedbb34f75fe1"></a>
### `apps/console/packages/harness-mode/document-mentions.ts`

Provenance : produit. Empreinte : `7e09db1600b4a78da6afea6646cf3e012e380a2de47266fde779294031d3ca29`.

Imports locaux : [apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-e9b6912b7bfec801"></a>
### `apps/console/packages/harness-mode/documents.ts`

Provenance : produit. Empreinte : `f4cde2211c25ee6fdf3396b68e6a33fc9203587d31069129d8d8cfd8a7f6e674`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-c118b71ec5d9720b"></a>
### `apps/console/packages/harness-mode/identity.ts`

Provenance : produit. Empreinte : `23e0735f9124d9eacf7a245bec7259a531da93f784e328709d122e754516e510`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-1e169156c1f82777"></a>
### `apps/console/packages/harness-mode/knowledge.ts`

Provenance : produit. Empreinte : `53ba882dc3a49b47a779d929ce14e210fb7b4bf6aa5a4971af999f132a4487f3`.

Imports locaux : [apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-e6be6764762f94d4"></a>
### `apps/console/packages/harness-mode/model-catalog.ts`

Provenance : produit. Empreinte : `0f96b9940f8c48016064fd00220d76e8b7b0cadc04b2eb507b0116a5d4db9605`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/model-choice.ts](#script-9ecf13c47b65e37d).

<a id="script-9ecf13c47b65e37d"></a>
### `apps/console/packages/harness-mode/model-choice.ts`

Provenance : produit. Empreinte : `a5025b23bdc90089815432002ba4a487dc85816af8382813d1cf53a24b263cbc`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-ef533e695052618c"></a>
### `apps/console/packages/harness-mode/navigation.ts`

Provenance : produit. Empreinte : `28b508025709bcff8017d9c051b86f49e947ec1623b538fbc6eff0a43c16bbcc`.

Imports locaux : —.

<a id="script-2734432b5c6fa213"></a>
### `apps/console/packages/harness-mode/object-references.ts`

Provenance : produit. Empreinte : `608f6e8e6e735ded371dc0b9313898eb18e084e3658974d1efe4d4ab1432dcac`.

Imports locaux : —.

<a id="script-075156a85d053cd8"></a>
### `apps/console/packages/harness-mode/permissions.ts`

Provenance : produit. Empreinte : `c643eb0beaa342350573af1e4fb25a63fe4be51ee6e52266ea38e6f94a7e83b2`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-dbb421d6cdb21653"></a>
### `apps/console/packages/harness-mode/presentation.ts`

Provenance : produit. Empreinte : `5aaa1cafa96706b5fabfd64bebee9adb8cdd2bd203c45ace10d32706f8e888fd`.

Imports locaux : [apps/console/packages/harness-mode/context-meter.ts](#script-e7fcae7fd39728bb)<br>[apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e)<br>[apps/console/packages/harness-mode/documents.ts](#script-e9b6912b7bfec801).

<a id="script-d5b16f1745a5db16"></a>
### `apps/console/packages/harness-mode/sessions.ts`

Provenance : produit. Empreinte : `8b12532d4752d17801a0a1af86a2d7615590798103023762099a67882ded6df6`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-35e944293831c6d3"></a>
### `apps/console/packages/harness-mode/stream-recovery.ts`

Provenance : produit. Empreinte : `42f55cae9b643be2d7a1d7ee52df6bff0c788ffbe99d584b06e101cec473c2c1`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-7248677909006fbc"></a>
### `apps/console/packages/harness-mode/timeline.ts`

Provenance : produit. Empreinte : `9e96472be8e29f9bce33425f03918d713a84d1c348243089616b0dfb975714d1`.

Imports locaux : [apps/console/packages/harness-mode/contracts.ts](#script-3852574780eb527e).

<a id="script-39e9cf72b16153a6"></a>
### `apps/console/packages/harness-mode/utils.ts`

Provenance : produit. Empreinte : `1eb4613c238d5172a99cc9dcfbabe3d2d010d219be63fc973906378d617cea34`.

Imports locaux : —.

<a id="script-aeae1ab389f96670"></a>
### `apps/console/packages/shared/src/fileLinks.ts`

Provenance : T3 conservé. Empreinte : `a3fc61051a12bc886a2ce61387f505a79a42d94ad1b30486bc03d3b5b5cd265d`.

Imports locaux : [apps/console/packages/shared/src/path.ts](#script-f7a55db0f80b72f2).

<a id="script-dcfc43657089c976"></a>
### `apps/console/packages/shared/src/markdownGithubAlerts.ts`

Provenance : T3 conservé. Empreinte : `3cc32aa5fa31bb80be23969754b166a9212fd93a6a755b77eb87314750abc638`.

Imports locaux : —.

<a id="script-f3aa07b946a58661"></a>
### `apps/console/packages/shared/src/markdownLinks.ts`

Provenance : T3 conservé. Empreinte : `29c3b8480c5c78c7d71beb461a7a032e57640e9d149037ea8e3db9afb538e66c`.

Imports locaux : [apps/console/packages/shared/src/fileLinks.ts](#script-aeae1ab389f96670)<br>[apps/console/packages/shared/src/path.ts](#script-f7a55db0f80b72f2).

<a id="script-938323822899b819"></a>
### `apps/console/packages/shared/src/markdownListIndentation.ts`

Provenance : T3 conservé. Empreinte : `1523de8ba8cca872cbc27bd500663689dd7880bef353fd04838d2b535f077d11`.

Imports locaux : —.

<a id="script-26fc496c20de1a31"></a>
### `apps/console/packages/shared/src/markdownPipeline.ts`

Provenance : T3 adapté. Empreinte : `7e6ae7dd66c7a738c3a8a3107a99f67375208b1ce16359a1f5319084ce86af3f`.

Imports locaux : [apps/console/packages/shared/src/markdownGithubAlerts.ts](#script-dcfc43657089c976)<br>[apps/console/packages/shared/src/markdownLinks.ts](#script-f3aa07b946a58661)<br>[apps/console/packages/shared/src/markdownListIndentation.ts](#script-938323822899b819)<br>[apps/console/packages/shared/src/markdownWindowsPaths.ts](#script-ce0b20c18c7c84cd).

<a id="script-ce0b20c18c7c84cd"></a>
### `apps/console/packages/shared/src/markdownWindowsPaths.ts`

Provenance : T3 conservé. Empreinte : `d355175a5f41b754952f6c75fb97d3e6231361a99fe282a97b77e8aab02cc3cc`.

Imports locaux : [apps/console/packages/shared/src/path.ts](#script-f7a55db0f80b72f2).

<a id="script-f7a55db0f80b72f2"></a>
### `apps/console/packages/shared/src/path.ts`

Provenance : T3 conservé. Empreinte : `5d8e50477165341bff87df2c12208b87f6f4d1363b3497d141de1ed0cdb3261c`.

Imports locaux : —.

## apps/console/scripts

<a id="script-eb116444dd0c2a76"></a>
### `apps/console/scripts/build-harness-desktop.mjs`

Provenance : produit. Empreinte : `f7b3bb8febc359b84a98248ea2f0a5f0cce6bfd5a2fe6e04fe118e00d178aeb6`.

Imports locaux : —.

<a id="script-bf9c3917a15c873d"></a>
### `apps/console/scripts/harness-license-inventory.mjs`

Provenance : produit. Empreinte : `783ce0b966509f4e5b1c591d548d1f8807a35f2ecd7a83a78e7df70124386afe`.

Imports locaux : —.

<a id="script-db3f829398f00616"></a>
### `apps/console/scripts/harness-nsis-reader.cjs`

Provenance : produit. Empreinte : `3101cf80b1142695cc2197377299049f9ea7a8a0989546cfb0a47a7722591117`.

Imports locaux : —.

<a id="script-de6e83e812edf658"></a>
### `apps/console/scripts/knowledge-wire.ts`

Provenance : produit. Empreinte : `2c76c4c7b0ed4f6cf5655c5fb6e9f8998a908d503b9a93006fb76ec95bd3973f`.

Imports locaux : [apps/console/packages/harness-mode/client.ts](#script-c9fab53ffea05bbf)<br>[apps/console/packages/harness-mode/knowledge.ts](#script-1e169156c1f82777).

<a id="script-42133651903c30b7"></a>
### `apps/console/scripts/sync-harness-version.mjs`

Provenance : produit. Empreinte : `ee45a84fee7dfad0a5bc7c5077256628f5ae3d3bbc814a0d8f299962387778c7`.

Imports locaux : —.

## apps/console/vite.harness.config.ts

<a id="script-0157970d8bd2d15d"></a>
### `apps/console/vite.harness.config.ts`

Provenance : produit. Empreinte : `4f69af278b37493d2dc7abfe2b4c3ad593e71fcb38904857ddc046d79a86a0bd`.

Imports locaux : [apps/console/packages/harness-mode/build-boundary.ts](#script-40f7a7d8e735fbe6).

## Racine

<a id="script-50d51a233d8ff488"></a>
### `install.ps1`

Provenance : opérateur. Empreinte : `0ce6fe9e1dc7afc463a68b91b1588583ae6a571d79ebd3677cd00348553bf3b4`.

Imports locaux : —.

<a id="script-a5fa297e66b71ac1"></a>
### `install.py`

Provenance : opérateur. Empreinte : `f11862405f44112d472e5fdcf69fd6c3065d90603094f3716bb302a4ad0d5197`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 231).

<a id="script-043df5bdbf6639d7"></a>
### `install.sh`

Provenance : opérateur. Empreinte : `4ad4483793689254ee50e449e5eac8bc4670c9b2e9f9961c2ba850dc8632fcec`.

Imports locaux : —.

## product

<a id="script-32e951035a48cb69"></a>
### `product/connectors/trusted_backend.py`

Provenance : produit. Empreinte : `578fe9530296c77f657b14d1ddc83fde26c3e1c8363d1cbec6c181204b2ce876`.

Imports locaux : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/product_cli.py](#script-d674a249c352c68f).

Appels via imports résolus : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/product_cli.py](#script-d674a249c352c68f).

<a id="script-25f6d9bb8908d7e8"></a>
### `product/deployment/healthcheck.py`

Provenance : produit. Empreinte : `f13b8938557064d55022aa4e0473396fd097d2be7ac973fd240d791dece01b13`.

Imports locaux : —.

<a id="script-484fd52b10436d0c"></a>
### `product/deployment/prepare_context.py`

Provenance : produit. Empreinte : `8ccfc8c79e8005fd3e8f760f6bb1fd519698bbcebc5eaaa159b8a7bea5298f23`.

Imports locaux : —.

<a id="script-434088b5c66d3b94"></a>
### `product/gateway/install_gateway.py`

Provenance : produit. Empreinte : `945515fe5aa2f56f4c075b0260c05a81b30e876f3cce6d47126ad7a0831bdc4e`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 100), `subprocess.run` (ligne 150).

<a id="script-8b274c6f5f3f840a"></a>
### `product/installers/install-server.sh`

Provenance : produit. Empreinte : `6352f4448aa9ff0afd9e07a5d96ecb5da94c2d3d3eee68f54f9ddb2668b837fd`.

Imports locaux : —.

<a id="script-967fb847dbd1add7"></a>
### `product/installers/install_server.py`

Provenance : produit. Empreinte : `8fe6bd40ded09ae6c586a131c571d07c35aa4499cbf544452ed52f82d1d64aa6`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 90).

<a id="script-cd73f9dbaac0726b"></a>
### `product/installers/reboot-harness.bsh`

Provenance : produit. Empreinte : `37d8a8f44744930a98bd4001940d440ce6334257d7bcd3e00b6dcb080611fa0a`.

Imports locaux : —.

## src/harness/__init__.py

<a id="script-a86bdfa0ae877eff"></a>
### `src/harness/__init__.py`

Provenance : produit. Empreinte : `0f599f21f5f6c1cf1e4b672cf7ad5f7e1e6b6c9c6be483135127127e1b447708`.

Imports locaux : —.

## src/harness/__main__.py

<a id="script-ba7602dbf6b15b22"></a>
### `src/harness/__main__.py`

Provenance : produit. Empreinte : `935a1c1166b0c1ea35a82256345000bf2c73ded718d77773bc27a71ecce28f7d`.

Imports locaux : [src/harness/cli.py](#script-68128b515445c25f).

Appels via imports résolus : [src/harness/cli.py](#script-68128b515445c25f).

## src/harness/access.py

<a id="script-c2fcc60b8dbe5952"></a>
### `src/harness/access.py`

Provenance : produit. Empreinte : `3aaf7c05be763f7ef68b646595996074590d1deb2a9caef146cc77fd734a864c`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b).

## src/harness/analysis

<a id="script-0d434eccfe9da22f"></a>
### `src/harness/analysis/__init__.py`

Provenance : produit. Empreinte : `41b452035e7b086c3a34b27790f30beb2e1df990f14ea8a2c1bbcf1061becd65`.

Imports locaux : —.

<a id="script-04e1147752dfac23"></a>
### `src/harness/analysis/errors.py`

Provenance : produit. Empreinte : `dfd1a45e20bac59659e8b696fcda796399dc93bcdb951fcc8e360776c8b6b981`.

Imports locaux : —.

<a id="script-b56a84fe8d401cc2"></a>
### `src/harness/analysis/measure.py`

Provenance : produit. Empreinte : `4c2d45fce9480619c47bb0d71ec712ce5d74b92d389e2018b814fac66940b42e`.

Imports locaux : —.

<a id="script-ba324731a6a83808"></a>
### `src/harness/analysis/plans.py`

Provenance : produit. Empreinte : `e024a7bc15c8bc90865185b4eb2f2eaf9fa6c225c610e8d669f108d2b3e26a49`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-53023a34070c7271"></a>
### `src/harness/analysis/quality.py`

Provenance : produit. Empreinte : `123e25c60fd68822b683d39e4b000a504323ae291a97641011b2b22d16082677`.

Imports locaux : [src/harness/analysis/measure.py](#script-b56a84fe8d401cc2).

Appels via imports résolus : [src/harness/analysis/measure.py](#script-b56a84fe8d401cc2).

<a id="script-6b835780c752e417"></a>
### `src/harness/analysis/quality_history.py`

Provenance : produit. Empreinte : `3e87b3a3d3e32f83457b315a69fde2294486c63993218b48041e6805cd83d0ef`.

Imports locaux : [src/harness/analysis/quality.py](#script-53023a34070c7271).

Appels via imports résolus : [src/harness/analysis/quality.py](#script-53023a34070c7271).

<a id="script-45511a87a18cf041"></a>
### `src/harness/analysis/settings.py`

Provenance : produit. Empreinte : `5be949e65092d76208f8149452f3e2b8963a49413319f1aef5d4beab17f22304`.

Imports locaux : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e).

<a id="script-6e836b7d84954f69"></a>
### `src/harness/analysis/settings_tools.py`

Provenance : produit. Empreinte : `f65c9063e190b9c67426ce50503fa521914624912d1a4e193cf04e9a08b0521d`.

Imports locaux : [src/harness/analysis/settings.py](#script-45511a87a18cf041)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585).

## src/harness/app.py

<a id="script-7a5267f3571fc562"></a>
### `src/harness/app.py`

Provenance : produit. Empreinte : `71971500d091da9690f632e54418db2500bea3367c48e93182797a7071a073ad`.

Imports locaux : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/plugins/evidence.py](#script-fa8508ea2d60a458)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

Appels via imports résolus : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/plugins/evidence.py](#script-fa8508ea2d60a458)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

## src/harness/assessment

<a id="script-7ffe23e73da20708"></a>
### `src/harness/assessment/__init__.py`

Provenance : produit. Empreinte : `3150d8ff42291b8c402fd043ff91054d45353c9752fe5de6e9aae5736cafaa5c`.

Imports locaux : [src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/assessment/engine.py](#script-3ef35fb1013fc5be).

<a id="script-84bd951b7e566719"></a>
### `src/harness/assessment/collectors.py`

Provenance : produit. Empreinte : `3a24650ce97999b0b3c998d660ec37f7ef9d9fe810850110d19a7332016df621`.

Imports locaux : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

Appels via imports résolus : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

<a id="script-97f136ffb4914e39"></a>
### `src/harness/assessment/contracts.py`

Provenance : produit. Empreinte : `aa183cf93633693ae56131f91c5dadcff85157d74f2d8d483bde0bf8eb443837`.

Imports locaux : [src/harness/core/registry.py](#script-a6659eccfcd8d186).

Appels via imports résolus : [src/harness/core/registry.py](#script-a6659eccfcd8d186).

<a id="script-3ef35fb1013fc5be"></a>
### `src/harness/assessment/engine.py`

Provenance : produit. Empreinte : `89a24020eb55e69c92ec4120dc9e31b242cca4451c9d802b0fc91932b8e38778`.

Imports locaux : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39).

Appels via imports résolus : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39).

## src/harness/cli.py

<a id="script-68128b515445c25f"></a>
### `src/harness/cli.py`

Provenance : produit. Empreinte : `0b84f23578a6f616eae8d60bdf351258fb508d2605e6bb6d72169be12c4a49ae`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/demo.py](#script-a7014362d113e192)<br>[src/harness/diagnostics.py](#script-b4f049d0c56a50b2)<br>[src/harness/models/__init__.py](#script-8345112dd838a8fc)<br>[src/harness/models/agent.py](#script-8b33924d0c733535)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/demo.py](#script-a7014362d113e192)<br>[src/harness/diagnostics.py](#script-b4f049d0c56a50b2)<br>[src/harness/models/__init__.py](#script-8345112dd838a8fc)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326).

## src/harness/clients

<a id="script-cfb0ccbc0771cc6c"></a>
### `src/harness/clients/__init__.py`

Provenance : produit. Empreinte : `2541d227496d82b061a124f65190ba93f3254a8c04ddf291593c8ec4b9fe5175`.

Imports locaux : [src/harness/clients/export.py](#script-3d8abaf257d7c072).

<a id="script-19e4f4a3a084420b"></a>
### `src/harness/clients/__main__.py`

Provenance : produit. Empreinte : `778cbc9435d4920a55b4fdfd44a1dbbb9e9c515fe25ad92825a5af53f988f1a6`.

Imports locaux : [src/harness/clients/export.py](#script-3d8abaf257d7c072).

Appels via imports résolus : [src/harness/clients/export.py](#script-3d8abaf257d7c072).

<a id="script-a3ec3872e62ac638"></a>
### `src/harness/clients/discovery.py`

Provenance : produit. Empreinte : `5468b5deb99ababdfd2078c9de969817b32db1f5f5478cc9d5a9536ac040c4cb`.

Imports locaux : [src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-7b2945e76caa1bec"></a>
### `src/harness/clients/empirical.py`

Provenance : produit. Empreinte : `713945241c7ee54694cc46ac5c131bffe83bc36f684a934e59d2c269b87e00d5`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

<a id="script-3d8abaf257d7c072"></a>
### `src/harness/clients/export.py`

Provenance : produit. Empreinte : `0e77d8a722dd0695f5b7ef37e605ff335a6e7e6f80b4161422a49404f068d64a`.

Imports locaux : [src/harness/clients/git_hooks.py](#script-1850ba1dcff472d4)<br>[src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/playbooks.py](#script-59126fe85363af1d)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/security.py](#script-51be9a37b7041988).

Appels via imports résolus : [src/harness/clients/git_hooks.py](#script-1850ba1dcff472d4)<br>[src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/playbooks.py](#script-59126fe85363af1d)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/security.py](#script-51be9a37b7041988).

<a id="script-1850ba1dcff472d4"></a>
### `src/harness/clients/git_hooks.py`

Provenance : produit. Empreinte : `8b8dbff93dde5b3102babea1cf7c804248aae9aa96046423408b28d55c9afd0a`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 62), `subprocess.run` (ligne 246).

<a id="script-0986ede11d338b17"></a>
### `src/harness/clients/governed.py`

Provenance : produit. Empreinte : `0f504793473256b7c93dc8a5bb2d7cc4aeeabea3fb670225b35244e1579ae8e6`.

Imports locaux : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec)<br>[src/harness/clients/playbooks.py](#script-59126fe85363af1d)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4).

Appels via imports résolus : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec)<br>[src/harness/clients/playbooks.py](#script-59126fe85363af1d)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4).

<a id="script-f75eb1e620a1ef8a"></a>
### `src/harness/clients/guards.py`

Provenance : produit. Empreinte : `a877f7c5147beff903279abff7517ff0f07640b7837543ffb4d87c734dd7aeb2`.

Imports locaux : —.

<a id="script-324120ccccc6d3ff"></a>
### `src/harness/clients/hook_receipts.py`

Provenance : produit. Empreinte : `6240888ab4a8be85306a26ede76048f6369f1310bab3b661125173e7a1c817bb`.

Imports locaux : —.

<a id="script-873385d7ad3ba50b"></a>
### `src/harness/clients/hooks.py`

Provenance : produit. Empreinte : `3f303cad8313e584db27637ce1f9067631a15049a9e12472e3a2b3112bfa0550`.

Imports locaux : [src/harness/clients/discovery.py](#script-a3ec3872e62ac638)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/guards.py](#script-f75eb1e620a1ef8a)<br>[src/harness/clients/knowledge.py](#script-5e78764b60097c7d)<br>[src/harness/clients/proofs.py](#script-81f9d371356f7be3)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/clients/discovery.py](#script-a3ec3872e62ac638)<br>[src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/guards.py](#script-f75eb1e620a1ef8a)<br>[src/harness/clients/knowledge.py](#script-5e78764b60097c7d)<br>[src/harness/clients/proofs.py](#script-81f9d371356f7be3)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-5e78764b60097c7d"></a>
### `src/harness/clients/knowledge.py`

Provenance : produit. Empreinte : `dc4ba57464504d50be9d8018465238abbe6f7a7f9d73e7923b8c6c776c8da3d2`.

Imports locaux : [src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-59126fe85363af1d"></a>
### `src/harness/clients/playbooks.py`

Provenance : produit. Empreinte : `bbfff7e10f073daf9e4339da4f6e455ffc69395198d8e209d7de18eabb36ca87`.

Imports locaux : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec).

<a id="script-ae533c4fc561eff0"></a>
### `src/harness/clients/policy.py`

Provenance : produit. Empreinte : `44c0aa1553f2f03544dc4a166ed32b7e344818ee129830b738c092f69cbe2150`.

Imports locaux : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec)<br>[src/harness/clients/routing.py](#script-b0dea7b024080d6b).

<a id="script-81f9d371356f7be3"></a>
### `src/harness/clients/proofs.py`

Provenance : produit. Empreinte : `33800c5c9c56518cd229f785979926d6a59d8e9d6ce15d2f2031b5f5a2143953`.

Imports locaux : [src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

Appels via imports résolus : [src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

<a id="script-b0dea7b024080d6b"></a>
### `src/harness/clients/routing.py`

Provenance : produit. Empreinte : `a840f6fafd467e83627e2153786e79abcd0242d99bbacfa4fdeaafd257c2c664`.

Imports locaux : —.

<a id="script-51be9a37b7041988"></a>
### `src/harness/clients/security.py`

Provenance : produit. Empreinte : `ee91c541cfaaeccc14cf1f784390b8e98d75c76c4c6a5a6fd0a023b3ed339a7c`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 226), `socket.socket` (ligne 243), `subprocess.run` (ligne 254).

<a id="script-3b70d57c63cd0ba4"></a>
### `src/harness/clients/workflows.py`

Provenance : produit. Empreinte : `22e174cf63f85e778ed9dc8f23ce605ae4993205cc70ea37d05a0496e69b1669`.

Imports locaux : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/clients/empirical.py](#script-7b2945e76caa1bec)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

## src/harness/compat

<a id="script-96312427ded9dc98"></a>
### `src/harness/compat/__init__.py`

Provenance : produit. Empreinte : `2633cf544acc82c1fc086e3155eb3d44eacba3d86cc400575dcbe53060684d92`.

Imports locaux : [src/harness/compat/bridge.py](#script-498e8996a2760b10).

<a id="script-fd9e4d413c17ae24"></a>
### `src/harness/compat/action_preview.py`

Provenance : produit. Empreinte : `191c086d213b27389f543596b52a9c1c899337d4e014c89dd026fb6a5fbd51ed`.

Imports locaux : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-15ca16510cac60bb"></a>
### `src/harness/compat/artifacts.py`

Provenance : produit. Empreinte : `f523912a8f01b708b34741e0a530df6ca059de4d4007c688be0e335b87182662`.

Imports locaux : —.

<a id="script-a7fcde22262ffd9b"></a>
### `src/harness/compat/auxiliary.py`

Provenance : produit. Empreinte : `128572188743e237d0170c601bfa4f7a5895c65abbf43108bda916ccee1449e9`.

Imports locaux : [src/harness/analysis/settings.py](#script-45511a87a18cf041)<br>[src/harness/analysis/settings_tools.py](#script-6e836b7d84954f69)<br>[src/harness/compat/catalogue_assurance.py](#script-106a36a17f1ba8b3)<br>[src/harness/compat/governed.py](#script-eb9c905d3ada5ced)<br>[src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/annotation_store.py](#script-4287d02cd509f545)<br>[src/harness/knowledge/join_store.py](#script-31546b7d9088ba5e)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/demonstrability_score.py](#script-48120f21fc0c9c18)<br>[src/harness/telemetry/mcp_perf.py](#script-6defdc2f72632ece)<br>[src/harness/telemetry/tools.py](#script-35b4cba4d408e448)<br>[src/harness/telemetry/usage_tracker.py](#script-5101927c1e222b3b).

Appels via imports résolus : [src/harness/analysis/settings.py](#script-45511a87a18cf041)<br>[src/harness/analysis/settings_tools.py](#script-6e836b7d84954f69)<br>[src/harness/compat/catalogue_assurance.py](#script-106a36a17f1ba8b3)<br>[src/harness/compat/governed.py](#script-eb9c905d3ada5ced)<br>[src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/annotation_store.py](#script-4287d02cd509f545)<br>[src/harness/knowledge/join_store.py](#script-31546b7d9088ba5e)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/demonstrability_score.py](#script-48120f21fc0c9c18)<br>[src/harness/telemetry/mcp_perf.py](#script-6defdc2f72632ece)<br>[src/harness/telemetry/tools.py](#script-35b4cba4d408e448).

<a id="script-498e8996a2760b10"></a>
### `src/harness/compat/bridge.py`

Provenance : produit. Empreinte : `f0351c6ffde6d809b67c6130edd97d9458204a38b9d54db3c8036ded7caf4517`.

Imports locaux : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/compat/action_preview.py](#script-fd9e4d413c17ae24)<br>[src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/compat/auxiliary.py](#script-a7fcde22262ffd9b)<br>[src/harness/compat/canonical.py](#script-d08700908644e679)<br>[src/harness/compat/catalog_bridge.py](#script-59364524ff290fd3)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/compat/descriptions.py](#script-6fa74937eb338cc0)<br>[src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/compat/file_worker.py](#script-5fb9c2b09a82fc4d)<br>[src/harness/compat/files.py](#script-8fb293539fca1d02)<br>[src/harness/compat/governed.py](#script-eb9c905d3ada5ced)<br>[src/harness/compat/measurements.py](#script-e47fe474e4ff0288)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/compat/queries.py](#script-791bf7f962bda48d)<br>[src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/compat/relationships.py](#script-a9a31eaa5a257b90)<br>[src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/compat/tracing.py](#script-c6f905f27ae36d8e)<br>[src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/observations.py](#script-84cbbff1a4892d7c)<br>[src/harness/data/service.py](#script-b2f37017344de19f)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/files/service.py](#script-75bf2355e5a2cd49)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510).

Appels via imports résolus : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/compat/action_preview.py](#script-fd9e4d413c17ae24)<br>[src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/compat/auxiliary.py](#script-a7fcde22262ffd9b)<br>[src/harness/compat/canonical.py](#script-d08700908644e679)<br>[src/harness/compat/catalog_bridge.py](#script-59364524ff290fd3)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/compat/file_worker.py](#script-5fb9c2b09a82fc4d)<br>[src/harness/compat/files.py](#script-8fb293539fca1d02)<br>[src/harness/compat/governed.py](#script-eb9c905d3ada5ced)<br>[src/harness/compat/measurements.py](#script-e47fe474e4ff0288)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/compat/queries.py](#script-791bf7f962bda48d)<br>[src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/compat/relationships.py](#script-a9a31eaa5a257b90)<br>[src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/compat/tracing.py](#script-c6f905f27ae36d8e)<br>[src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/observations.py](#script-84cbbff1a4892d7c)<br>[src/harness/data/service.py](#script-b2f37017344de19f)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/files/service.py](#script-75bf2355e5a2cd49)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510).

<a id="script-d08700908644e679"></a>
### `src/harness/compat/canonical.py`

Provenance : produit. Empreinte : `af59c262455d895141447f6106b4aaf83b7e40d88f985664b8dbc825a7ce2386`.

Imports locaux : [src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

<a id="script-14d5ef42d2d0048d"></a>
### `src/harness/compat/catalog.py`

Provenance : produit. Empreinte : `d0042e530346b03c8acb5b547b417caeb5fadace43266c822a0d1defab391644`.

Imports locaux : —.

<a id="script-59364524ff290fd3"></a>
### `src/harness/compat/catalog_bridge.py`

Provenance : produit. Empreinte : `1d2ce956b663e122d4f4628638d6c20adbdce252d94ae30273a386b8c66fde67`.

Imports locaux : [src/harness/compat/column_projection.py](#script-ba5fe624ec5fb03e)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/knowledge_read_model.py](#script-79655dbc8453e68f)<br>[src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/relation_identity.py](#script-50f79ebce6d8a2b4)<br>[src/harness/knowledge/annotation_store.py](#script-4287d02cd509f545)<br>[src/harness/knowledge/join_store.py](#script-31546b7d9088ba5e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/compat/column_projection.py](#script-ba5fe624ec5fb03e)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

<a id="script-106a36a17f1ba8b3"></a>
### `src/harness/compat/catalogue_assurance.py`

Provenance : produit. Empreinte : `dc08eed636bfaae96cbc11f043a06c8575a732fa3429ce3c5fbb24568e281e09`.

Imports locaux : [src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

Appels via imports résolus : [src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

<a id="script-ba5fe624ec5fb03e"></a>
### `src/harness/compat/column_projection.py`

Provenance : produit. Empreinte : `1592d1d69958e71bdd9824950411fd21dea5338d6013b3f4cbd7c72acf93b6f0`.

Imports locaux : [src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f).

Appels via imports résolus : [src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f).

<a id="script-50339c758d76838f"></a>
### `src/harness/compat/contracts.py`

Provenance : produit. Empreinte : `47f13d0c9e2253f9e7308efb2fdb0ff2dfb6ec440a642ef149ef317ec3fa2b84`.

Imports locaux : [src/harness/compat/relationships.py](#script-a9a31eaa5a257b90)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510).

Appels via imports résolus : [src/harness/compat/relationships.py](#script-a9a31eaa5a257b90)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510).

<a id="script-6fa74937eb338cc0"></a>
### `src/harness/compat/descriptions.py`

Provenance : produit. Empreinte : `c85a6870ba455f108e096a07c6d5041b01c09b9a5158a7e51e03db1608e30aaa`.

Imports locaux : —.

<a id="script-d0273953c89217b1"></a>
### `src/harness/compat/file_actions.py`

Provenance : produit. Empreinte : `5970754f710b63b82c33295faed2a81340f08cff681640ab061704ba98aeb1f6`.

Imports locaux : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b).

Appels via imports résolus : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b).

<a id="script-5fb9c2b09a82fc4d"></a>
### `src/harness/compat/file_worker.py`

Provenance : produit. Empreinte : `24518b65b4629ebe11623866f30a249b55c7b33a0b0140d615501cfe23eb021a`.

Imports locaux : [src/harness/files/execution.py](#script-e296a9bdd31c430c).

<a id="script-8fb293539fca1d02"></a>
### `src/harness/compat/files.py`

Provenance : produit. Empreinte : `de865c2cc3a96c3b1e3c68e7f6c54842115a93f5dc512a522bb1a836827e11e2`.

Imports locaux : —.

<a id="script-eb9c905d3ada5ced"></a>
### `src/harness/compat/governed.py`

Provenance : produit. Empreinte : `3308ec1af0122d2edfba6b89d7fd9546baf88176a555c26ef5e82284c235f5ce`.

Imports locaux : [src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

<a id="script-e47fe474e4ff0288"></a>
### `src/harness/compat/measurements.py`

Provenance : produit. Empreinte : `efa6c752ab8da0030fa37b0bfd671787c8c1c4cc86b19bcd33507354dfd19f58`.

Imports locaux : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/analysis/quality_history.py](#script-6b835780c752e417)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/compat/quality_observations.py](#script-f14d4b3c9a5efbd1)<br>[src/harness/compat/sqlite_measurements.py](#script-6bc5a0a992604504)<br>[src/harness/connectors/postgres_analysis.py](#script-8458fbe9b2bafdd9)<br>[src/harness/connectors/postgres_diagnostics.py](#script-5c9545f58983f20e)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/knowledge_read_model.py](#script-79655dbc8453e68f)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

Appels via imports résolus : [src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/analysis/quality_history.py](#script-6b835780c752e417)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/compat/quality_observations.py](#script-f14d4b3c9a5efbd1)<br>[src/harness/compat/sqlite_measurements.py](#script-6bc5a0a992604504)<br>[src/harness/connectors/postgres_analysis.py](#script-8458fbe9b2bafdd9)<br>[src/harness/connectors/postgres_diagnostics.py](#script-5c9545f58983f20e)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/knowledge_read_model.py](#script-79655dbc8453e68f)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

<a id="script-d380b8a4b46d6890"></a>
### `src/harness/compat/metadata.py`

Provenance : produit. Empreinte : `cb6710402fa84773f31490c6ab435d44869de8987e0854b80a48c237667de3c3`.

Imports locaux : [src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

<a id="script-f14d4b3c9a5efbd1"></a>
### `src/harness/compat/quality_observations.py`

Provenance : produit. Empreinte : `fad50ab52a59415ff1b357feb594488c64fca4785d51c5aa678ce8d954e0491f`.

Imports locaux : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77).

Appels via imports résolus : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77).

<a id="script-791bf7f962bda48d"></a>
### `src/harness/compat/queries.py`

Provenance : produit. Empreinte : `bfece80ed5194ff35d3cf28f9a960e5ba02a3bf1cc5bdc68473af33ae8f477db`.

Imports locaux : [src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sampling.py](#script-de8b1e1675b04678)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/results/values.py](#script-3efd5c5b87b3cb80)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sampling.py](#script-de8b1e1675b04678)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/results/values.py](#script-3efd5c5b87b3cb80)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-92e8aba3a32f4562"></a>
### `src/harness/compat/query_broker.py`

Provenance : produit. Empreinte : `5d0d471c375c4ecdf8fcdbd31e557e2d0064f7307ae28faff081328358c07c3c`.

Imports locaux : [src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

Appels via imports résolus : [src/harness/connectors/query_execution.py](#script-779e532f641636db)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

Frontières à résoudre à l’exécution : `socket.socket` (ligne 188).

<a id="script-fe1dadb9898d64c3"></a>
### `src/harness/compat/ranking.py`

Provenance : produit. Empreinte : `bab406ae5e8e64042fbb51d136eae8da03cb1660d82101fe96993b0d69ca3c18`.

Imports locaux : —.

<a id="script-a9a31eaa5a257b90"></a>
### `src/harness/compat/relationships.py`

Provenance : produit. Empreinte : `ce1f15997619bc18455f6ba9c750e123aa6e887dab89190f92ca17072d936072`.

Imports locaux : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-c1f128d8cd62465c"></a>
### `src/harness/compat/semantics.py`

Provenance : produit. Empreinte : `d3699be59878ec746de624523fd2d38f82e35b15513596c51eb281724157509c`.

Imports locaux : [src/harness/core/semantics.py](#script-2c2f6b72db96fac7).

Appels via imports résolus : [src/harness/core/semantics.py](#script-2c2f6b72db96fac7).

<a id="script-6bc5a0a992604504"></a>
### `src/harness/compat/sqlite_measurements.py`

Provenance : produit. Empreinte : `411fbf216e11fccfd0b453b2520dddfe6edc155f143a3b9766ab27c9609075ac`.

Imports locaux : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/analysis/settings.py](#script-45511a87a18cf041)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/connectors/sqlite_analysis.py](#script-553ad10a375e65c8).

Appels via imports résolus : [src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/compat/metadata.py](#script-d380b8a4b46d6890)<br>[src/harness/connectors/sqlite_analysis.py](#script-553ad10a375e65c8).

<a id="script-c6f905f27ae36d8e"></a>
### `src/harness/compat/tracing.py`

Provenance : produit. Empreinte : `06848001b18003c5d99758b6022161fbb7bd5e56adfafa3e902ecf5b4e4bf942`.

Imports locaux : [src/harness/analysis/measure.py](#script-b56a84fe8d401cc2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd)<br>[src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

Appels via imports résolus : [src/harness/analysis/measure.py](#script-b56a84fe8d401cc2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd)<br>[src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

## src/harness/config.py

<a id="script-b6826be6fc7f4175"></a>
### `src/harness/config.py`

Provenance : produit. Empreinte : `df5b0127f3cbd0d48e715a24f3730bb4000ba44a040dabf9801da23cf9085387`.

Imports locaux : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/result_storage.py](#script-19b4e02e64e8ba82)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77).

Appels via imports résolus : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/result_storage.py](#script-19b4e02e64e8ba82)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/quality_monitoring.py](#script-aa7b1d938c4e5d77).

## src/harness/connectors

<a id="script-cdeac9e8c81026b2"></a>
### `src/harness/connectors/__init__.py`

Provenance : produit. Empreinte : `0bb6795cad63d18dbd0ff1c0b289cd3e281db708434368b53a25205ba1382748`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/composite.py](#script-acd216ea217a47bd)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dbt.py](#script-1252a49a5310e527)<br>[src/harness/connectors/identity.py](#script-68674019911140e4)<br>[src/harness/connectors/nifi.py](#script-cb7d32e6d17e1329)<br>[src/harness/connectors/powerbi.py](#script-68589b9963b5a1c1)<br>[src/harness/connectors/registry.py](#script-be64664c64f19943)<br>[src/harness/connectors/snapshot.py](#script-21bc0b376f7b5525)<br>[src/harness/connectors/sql.py](#script-8c5c1d101140b29c)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/composite.py](#script-acd216ea217a47bd)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/registry.py](#script-be64664c64f19943)<br>[src/harness/connectors/snapshot.py](#script-21bc0b376f7b5525)<br>[src/harness/connectors/sql.py](#script-8c5c1d101140b29c)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

<a id="script-dbe9309cfb2f0b34"></a>
### `src/harness/connectors/base.py`

Provenance : produit. Empreinte : `70dccd03c1a10d341cf3cb42bb570d9faef1517347094c1afd674a5697362c4e`.

Imports locaux : [src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/identity.py](#script-68674019911140e4)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

Appels via imports résolus : [src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/identity.py](#script-68674019911140e4).

<a id="script-acd216ea217a47bd"></a>
### `src/harness/connectors/composite.py`

Provenance : produit. Empreinte : `2eaea9d486d5d0b07b3b4863092195405460aa52b65e943e55e08a9dba482eae`.

Imports locaux : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dbt.py](#script-1252a49a5310e527)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

Appels via imports résolus : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

<a id="script-46af099eb10dc4ad"></a>
### `src/harness/connectors/contracts.py`

Provenance : produit. Empreinte : `b6e874566a063441c21cec9df78a6ad9f2829645fd04c93f7d3d181b829262d1`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a).

<a id="script-62e042abb9fe15ce"></a>
### `src/harness/connectors/dax.py`

Provenance : produit. Empreinte : `2c2d0a50c057c9909acaab965d0a8e760749a1f24a4c3964c84d93fd4152ace6`.

Imports locaux : —.

<a id="script-1252a49a5310e527"></a>
### `src/harness/connectors/dbt.py`

Provenance : produit. Empreinte : `521ade26075d37c0bbefb2d95daf13eb91c5b757c235d0561c656e334483bf8f`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dbt_keys.py](#script-f4d4ef61c2aa73e2)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dbt_keys.py](#script-f4d4ef61c2aa73e2)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5).

<a id="script-f4d4ef61c2aa73e2"></a>
### `src/harness/connectors/dbt_keys.py`

Provenance : produit. Empreinte : `025c661ad8a1be8c2f917b6a7f43c43809d411529d12cc4886cd784508fd960b`.

Imports locaux : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

<a id="script-68674019911140e4"></a>
### `src/harness/connectors/identity.py`

Provenance : produit. Empreinte : `922de89b2a13eff345879c709c52b3fb01054ab2a4c95b7715a75baa732317e3`.

Imports locaux : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

<a id="script-08ddabdbb167624b"></a>
### `src/harness/connectors/metadata_queries.py`

Provenance : produit. Empreinte : `eeb2362014dcf7ea8e0ab00456fcc7500149a8d3833767302179d4098dd42edc`.

Imports locaux : —.

<a id="script-cb7d32e6d17e1329"></a>
### `src/harness/connectors/nifi.py`

Provenance : produit. Empreinte : `75ca66a8a53fd1ce75b322a14a49e804bd9cc8f6ae7ce50f25bc90b6a703f438`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/nifi_signal.py](#script-ede1d9be263e0546)<br>[src/harness/connectors/nifi_transport.py](#script-6c890d9581956d94)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/nifi_signal.py](#script-ede1d9be263e0546)<br>[src/harness/connectors/nifi_transport.py](#script-6c890d9581956d94)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

<a id="script-ede1d9be263e0546"></a>
### `src/harness/connectors/nifi_signal.py`

Provenance : produit. Empreinte : `6463fce64016a40e9eaf44717bf7b2acd2dfa62b69ef8140f414e99fdddc8789`.

Imports locaux : [src/harness/connectors/nifi.py](#script-cb7d32e6d17e1329)<br>[src/harness/connectors/nifi_transport.py](#script-6c890d9581956d94)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/connectors/nifi.py](#script-cb7d32e6d17e1329)<br>[src/harness/connectors/nifi_transport.py](#script-6c890d9581956d94)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

<a id="script-6c890d9581956d94"></a>
### `src/harness/connectors/nifi_transport.py`

Provenance : produit. Empreinte : `9a184b738bff68d4d59dcec4caf460e32b2058c44aa236cebeadf14515aa808a`.

Imports locaux : —.

<a id="script-e1ad07ae9d295008"></a>
### `src/harness/connectors/postgres.py`

Provenance : produit. Empreinte : `4074bcf0d6ee0d73fc5f70791da23f7a96513876964aad1b8261232f8cdea2fc`.

Imports locaux : [src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

<a id="script-8458fbe9b2bafdd9"></a>
### `src/harness/connectors/postgres_analysis.py`

Provenance : produit. Empreinte : `40795529560fcba72cc59fbb830bca018aa4e61403618f887909656292671599`.

Imports locaux : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/connectors/sqlite_analysis.py](#script-553ad10a375e65c8).

Appels via imports résolus : [src/harness/analysis/errors.py](#script-04e1147752dfac23).

<a id="script-5c9545f58983f20e"></a>
### `src/harness/connectors/postgres_diagnostics.py`

Provenance : produit. Empreinte : `975eff5dcc4c5113e4a8eac02b3dbfcc5b5b6c0b9cccce5a27f7f9b40fecd39a`.

Imports locaux : [src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b).

Appels via imports résolus : [src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b).

<a id="script-68589b9963b5a1c1"></a>
### `src/harness/connectors/powerbi.py`

Provenance : produit. Empreinte : `d861eee7af978cb6c06125169260a8cfc4a963cfc740e33cbbbdae5f624cbbf4`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dax.py](#script-62e042abb9fe15ce)<br>[src/harness/connectors/dbt.py](#script-1252a49a5310e527)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/dax.py](#script-62e042abb9fe15ce)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221).

<a id="script-779e532f641636db"></a>
### `src/harness/connectors/query_execution.py`

Provenance : produit. Empreinte : `26a4db0e181e3ac352c55cb54800e6bcd4051fa30162b9b781f0c07aa0d50569`.

Imports locaux : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/metadata_queries.py](#script-08ddabdbb167624b)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-be64664c64f19943"></a>
### `src/harness/connectors/registry.py`

Provenance : produit. Empreinte : `dff7966a06858c988dbf9f902337ed9787cad1fc4d1199cbb4a41a081307533a`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad).

<a id="script-c9e1dd24f26cd70a"></a>
### `src/harness/connectors/relation_observations.py`

Provenance : produit. Empreinte : `565b2ba81a2e7d71bed19b95741679836886db1e3ffaeeeefbba42156ab4bf58`.

Imports locaux : [src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-21bc0b376f7b5525"></a>
### `src/harness/connectors/snapshot.py`

Provenance : produit. Empreinte : `9e5e3711c0a4c20b08aa5237683f7d994f839f4ec9c19bc3c91742adc0a8d680`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-8c5c1d101140b29c"></a>
### `src/harness/connectors/sql.py`

Provenance : produit. Empreinte : `fcd6aa422ee091c74c60243f20960bd6c491c37a0a324f68d9851d513b0f34fd`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/postgres.py](#script-e1ad07ae9d295008)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/connectors/postgres.py](#script-e1ad07ae9d295008)<br>[src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-553ad10a375e65c8"></a>
### `src/harness/connectors/sqlite_analysis.py`

Provenance : produit. Empreinte : `77b2c642bb7db9e2ce797eec7081158b86aab0543de97d6255de54ba132aca1d`.

Imports locaux : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/analysis/errors.py](#script-04e1147752dfac23)<br>[src/harness/analysis/plans.py](#script-ba324731a6a83808)<br>[src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

## src/harness/context

<a id="script-4131be6a7fd69b4a"></a>
### `src/harness/context/__init__.py`

Provenance : produit. Empreinte : `53019be73858ae1ec8f25b671c767cb062a0568dda1a3325a383505497fb4765`.

Imports locaux : [src/harness/context/budget.py](#script-2519faed919c0a42)<br>[src/harness/context/token_counting.py](#script-1fc85e04b8a85d4d).

<a id="script-2519faed919c0a42"></a>
### `src/harness/context/budget.py`

Provenance : produit. Empreinte : `13a6aba141c60970b6b3d1d0f7a5f6046410b148c854e91513b46d003f96afd9`.

Imports locaux : [src/harness/context/token_counting.py](#script-1fc85e04b8a85d4d).

Appels via imports résolus : [src/harness/context/token_counting.py](#script-1fc85e04b8a85d4d).

<a id="script-f50c7a8587ab03bf"></a>
### `src/harness/context/contracts.py`

Provenance : produit. Empreinte : `cdbd57485cbdcdc5b74bcae9f55b34ef2dc2a7da521e4f8d47ee52feaf887a5a`.

Imports locaux : —.

<a id="script-19002522683dc53e"></a>
### `src/harness/context/observations.py`

Provenance : produit. Empreinte : `e02377f56c88750893299cfb7573feca204bc543a1d3eab6b3deea94a5ac3d84`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/generations.py](#script-aed7d096c496bf68)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

<a id="script-101a297ed96ddb62"></a>
### `src/harness/context/results.py`

Provenance : produit. Empreinte : `c51b2f3fefb4d5cf28b1b7c03778bc93918e2870f90cae706ba540e16c8eed4c`.

Imports locaux : [src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/observations.py](#script-19002522683dc53e)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/observations.py](#script-19002522683dc53e)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-1fc85e04b8a85d4d"></a>
### `src/harness/context/token_counting.py`

Provenance : produit. Empreinte : `884d48d31a3edc45f5b7f78a272dc427f15a2f58d423426c15f35462cc9e992e`.

Imports locaux : —.

## src/harness/core

<a id="script-89ebba7c5c99225b"></a>
### `src/harness/core/__init__.py`

Provenance : produit. Empreinte : `e9fdff9e37b6210f28eb75cb1545cf6f007440a45db772740a05e143768c866e`.

Imports locaux : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/context.py](#script-cdf47fee6026586f)<br>[src/harness/core/contracts.py](#script-1597831d587cc939)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/core/runtime.py](#script-43eb2af1cc315194)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-626f1139848f6e79"></a>
### `src/harness/core/authorization.py`

Provenance : produit. Empreinte : `33d52c24048171eba45828882c0268943286bd60646cabf24df600641825ba66`.

Imports locaux : [src/harness/core/contracts.py](#script-1597831d587cc939)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-cdf47fee6026586f"></a>
### `src/harness/core/context.py`

Provenance : produit. Empreinte : `ef0f768f5f27e60a88f97630af95c01fc87a4ae68d320a180568320e73ff4c59`.

Imports locaux : —.

<a id="script-1597831d587cc939"></a>
### `src/harness/core/contracts.py`

Provenance : produit. Empreinte : `6fdb0ffd55f6ccb5536b293a0b2f57b8877bd523fd8b70709df5fbcf399549e6`.

Imports locaux : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/runtime.py](#script-43eb2af1cc315194)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7).

<a id="script-c5c0bb36c7d34d9d"></a>
### `src/harness/core/event_delivery.py`

Provenance : produit. Empreinte : `af3502b3ca98ab4f723dd62a53029fb880bcd0cd005a29b466bf3b54ede3c059`.

Imports locaux : —.

<a id="script-95bcf21afa7517bd"></a>
### `src/harness/core/observations.py`

Provenance : produit. Empreinte : `dcdab7ebc436f211e10ae3244e712b80f3aa673389b006285c7464451143f727`.

Imports locaux : [src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/results/contracts.py](#script-5886c70c5849a930)<br>[src/harness/results/file_relations.py](#script-3a480aca34078a65)<br>[src/harness/results/product_usage.py](#script-5caa1f8461efcdcd).

Appels via imports résolus : [src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/results/contracts.py](#script-5886c70c5849a930)<br>[src/harness/results/file_relations.py](#script-3a480aca34078a65)<br>[src/harness/results/product_usage.py](#script-5caa1f8461efcdcd).

<a id="script-a6659eccfcd8d186"></a>
### `src/harness/core/registry.py`

Provenance : produit. Empreinte : `03f05c90253a61b7b7d6770891469d68d65391ce807a7ab857a90ca0a3bfc87d`.

Imports locaux : [src/harness/core/contracts.py](#script-1597831d587cc939).

<a id="script-19b4e02e64e8ba82"></a>
### `src/harness/core/result_storage.py`

Provenance : produit. Empreinte : `9a4e3533aa41072f72c089dd3c1f1277b7fbcb4e2b993ce499375b98db8876d7`.

Imports locaux : —.

<a id="script-43eb2af1cc315194"></a>
### `src/harness/core/runtime.py`

Provenance : produit. Empreinte : `e357cd0275722b0942e73aa4c7555f0b5982eafe56e8e4677c70c16a351cffbf`.

Imports locaux : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/contracts.py](#script-1597831d587cc939)<br>[src/harness/core/event_delivery.py](#script-c5c0bb36c7d34d9d)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

Appels via imports résolus : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/core/contracts.py](#script-1597831d587cc939)<br>[src/harness/core/event_delivery.py](#script-c5c0bb36c7d34d9d)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-2c2f6b72db96fac7"></a>
### `src/harness/core/semantics.py`

Provenance : produit. Empreinte : `fc260cddcf9475f3152c842d50fe7ecdd7b1b3c0678890c3c84eaec2f3059e49`.

Imports locaux : —.

<a id="script-f52e82af0769c9c2"></a>
### `src/harness/core/store.py`

Provenance : produit. Empreinte : `8c5d908ed39ed62dc4f9f11c449b9491614f79ca500c7d1375f6234c704ddd56`.

Imports locaux : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

## src/harness/credential_encoding.py

<a id="script-641e764997547fce"></a>
### `src/harness/credential_encoding.py`

Provenance : produit. Empreinte : `cc761d565cb54804768578f23f3c871362134a645c771a0e1d8f1da8ad0a0db1`.

Imports locaux : —.

## src/harness/data

<a id="script-022aa6089ce272f8"></a>
### `src/harness/data/__init__.py`

Provenance : produit. Empreinte : `1bfcc40ea901cf34563c9e4a24fc015ca589c13d08d78d4855615e51eab5678f`.

Imports locaux : [src/harness/data/service.py](#script-b2f37017344de19f)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585).

<a id="script-bf4fa2715e129fc7"></a>
### `src/harness/data/annotations.py`

Provenance : produit. Empreinte : `230bb13087ee644d64e1e301db6e98a5ee2729dcdd94af0f990db425f078043d`.

Imports locaux : —.

<a id="script-f9b9c703a1c301c9"></a>
### `src/harness/data/catalog_assurance.py`

Provenance : produit. Empreinte : `51c3b76c654564b2235a91c12f6163d4ba8a25f24a56646438c6c3821ef7e058`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585).

<a id="script-36342339adb4e1ea"></a>
### `src/harness/data/catalog_freshness.py`

Provenance : produit. Empreinte : `96a4fc0f23ef0656fa8a7be1336ca27cf0baeca271899667e502fb26fcdbaf4c`.

Imports locaux : [src/harness/data/catalog_assurance.py](#script-f9b9c703a1c301c9).

<a id="script-026f7e08ea57dd2f"></a>
### `src/harness/data/catalog_index.py`

Provenance : produit. Empreinte : `56e8d8e92cbe8202f11b515654a263ba10c794c1101754e69de9082f421367c7`.

Imports locaux : [src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

Appels via imports résolus : [src/harness/compat/ranking.py](#script-fe1dadb9898d64c3)<br>[src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

<a id="script-00f1cc4817fad3b1"></a>
### `src/harness/data/file_delivery.py`

Provenance : produit. Empreinte : `78d0b218ad9246a68ae425addfab7c02c51659f24e36bba2f5d6623badbf7522`.

Imports locaux : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad).

Appels via imports résolus : [src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad).

<a id="script-79655dbc8453e68f"></a>
### `src/harness/data/knowledge_read_model.py`

Provenance : produit. Empreinte : `4f3aa1bcfc09d0d7aa9fa816bd723dba258d5d663f7fc69dff211472124f1f8a`.

Imports locaux : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2).

Appels via imports résolus : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2).

<a id="script-84cbbff1a4892d7c"></a>
### `src/harness/data/observations.py`

Provenance : produit. Empreinte : `89fb93254575a362fc5c3c023ae703ac4ffa6fccd4b1a1445b2ce958eec63e18`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

<a id="script-c1f2f91f0f59a1ff"></a>
### `src/harness/data/orchestration.py`

Provenance : produit. Empreinte : `ac360496418413e864d4059fa7b7d31d05b8c5ad696f8e64dae09adba4c3e204`.

Imports locaux : [src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/file_delivery.py](#script-00f1cc4817fad3b1)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

Appels via imports résolus : [src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/file_delivery.py](#script-00f1cc4817fad3b1)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

<a id="script-409b926a50ed2bc1"></a>
### `src/harness/data/query_session.py`

Provenance : produit. Empreinte : `9fd434cb215846f3f47e6e8e23f82387963d80c3881814c821804eed0774c365`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/results/values.py](#script-3efd5c5b87b3cb80)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/results/values.py](#script-3efd5c5b87b3cb80)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-37f0f92280188e3d"></a>
### `src/harness/data/relation_compatibility.py`

Provenance : produit. Empreinte : `f96039405652695f25af4d4b5f0a33b96e97ffe38dddb5ca4bba42c102c2271a`.

Imports locaux : —.

<a id="script-50f79ebce6d8a2b4"></a>
### `src/harness/data/relation_identity.py`

Provenance : produit. Empreinte : `ee2f6489614661a89b00af84f38084f85acb08b2f2afdf14fc0a5a0bfeba378a`.

Imports locaux : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d).

Appels via imports résolus : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d).

<a id="script-9e7f2669102354f3"></a>
### `src/harness/data/relationships.py`

Provenance : produit. Empreinte : `4047361ce99fdaaa05b24c4e76c02b82fc6b10ffc0343f1023a21cec559f7776`.

Imports locaux : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/methodology.py](#script-6562d92ba4b82afa).

Appels via imports résolus : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/methodology.py](#script-6562d92ba4b82afa).

<a id="script-de8b1e1675b04678"></a>
### `src/harness/data/sampling.py`

Provenance : produit. Empreinte : `8f0f3c452645e99bd73b25b16611b9775d59a4f713a00bc72803511228193f4e`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-29e2afee66e0b5b5"></a>
### `src/harness/data/search.py`

Provenance : produit. Empreinte : `01d46760b2879eaad412719d776fcb902addd67173355e56add4ed41ebbf7fbe`.

Imports locaux : [src/harness/data/visibility.py](#script-56e2ff55331ac52e).

Appels via imports résolus : [src/harness/data/visibility.py](#script-56e2ff55331ac52e).

<a id="script-b2f37017344de19f"></a>
### `src/harness/data/service.py`

Provenance : produit. Empreinte : `e6f9d419f23db6a5a37ff599d75c2e354fcb0bfaf597054c7e5f1d3387830ada`.

Imports locaux : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/knowledge_read_model.py](#script-79655dbc8453e68f)<br>[src/harness/data/relation_identity.py](#script-50f79ebce6d8a2b4)<br>[src/harness/data/relationships.py](#script-9e7f2669102354f3)<br>[src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/data/visibility.py](#script-56e2ff55331ac52e)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/access.py](#script-c2fcc60b8dbe5952)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/knowledge_read_model.py](#script-79655dbc8453e68f)<br>[src/harness/data/relation_identity.py](#script-50f79ebce6d8a2b4)<br>[src/harness/data/relationships.py](#script-9e7f2669102354f3)<br>[src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/data/visibility.py](#script-56e2ff55331ac52e)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

<a id="script-a2f58e7b07668585"></a>
### `src/harness/data/sources.py`

Provenance : produit. Empreinte : `d74f5a3e4edba28fde31251887a6dfc08a25413a1d59a9d95d1790343b543a54`.

Imports locaux : [src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/data/sampling.py](#script-de8b1e1675b04678)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

Appels via imports résolus : [src/harness/data/query_session.py](#script-409b926a50ed2bc1)<br>[src/harness/sql_policy.py](#script-d09f31599897adca).

<a id="script-56e2ff55331ac52e"></a>
### `src/harness/data/visibility.py`

Provenance : produit. Empreinte : `24068fc65f6361b0a51318a221ae15245f08c96f7683d22af2023885b3c36ac1`.

Imports locaux : —.

## src/harness/demo.py

<a id="script-a7014362d113e192"></a>
### `src/harness/demo.py`

Provenance : produit. Empreinte : `49f2dd69cbb21d3e27a67a278ee32b023a78a60156662678a15f7c43f99d7996`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb).

## src/harness/diagnostics.py

<a id="script-b4f049d0c56a50b2"></a>
### `src/harness/diagnostics.py`

Provenance : produit. Empreinte : `59a8b477091831f4e434868cfcaf6f980aa7463b42a6b5175f0ac58e9ef34338`.

Imports locaux : [src/harness/__init__.py](#script-a86bdfa0ae877eff).

## src/harness/files

<a id="script-3e42fd8f15b83c39"></a>
### `src/harness/files/__init__.py`

Provenance : produit. Empreinte : `f889c159410ddb2270061c498671b8bc5aec15f56162c0a18d99ae38e0841c14`.

Imports locaux : —.

<a id="script-99856139cf6e1f57"></a>
### `src/harness/files/cli.py`

Provenance : produit. Empreinte : `6d9dff10684a5e434a9b9fa98543bfb22504e397db64e0375390ce369bfd3ee9`.

Imports locaux : [src/harness/files/commands.py](#script-1f9129b130310220)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3).

Appels via imports résolus : [src/harness/files/commands.py](#script-1f9129b130310220)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3).

<a id="script-1f9129b130310220"></a>
### `src/harness/files/commands.py`

Provenance : produit. Empreinte : `ade341f28793312d175ce470dc1120eab879632414097abb76dc39c7af370424`.

Imports locaux : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/files/dependencies.py](#script-7a7f87bb4db82857)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510)<br>[src/harness/spreadsheets/joins.py](#script-1c0634c1136c1f30)<br>[src/harness/spreadsheets/workbook.py](#script-461c89ceb8a988f9).

Appels via imports résolus : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/files/dependencies.py](#script-7a7f87bb4db82857)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510)<br>[src/harness/spreadsheets/joins.py](#script-1c0634c1136c1f30)<br>[src/harness/spreadsheets/workbook.py](#script-461c89ceb8a988f9).

<a id="script-7a7f87bb4db82857"></a>
### `src/harness/files/dependencies.py`

Provenance : produit. Empreinte : `c965f8a41f72e948b0ae55d11b3bd848fd7d8e0e40ce22c95cdf8b0c331bbab8`.

Imports locaux : [src/harness/files/errors.py](#script-53681b4cb9310eb3).

Appels via imports résolus : [src/harness/files/errors.py](#script-53681b4cb9310eb3).

<a id="script-53681b4cb9310eb3"></a>
### `src/harness/files/errors.py`

Provenance : produit. Empreinte : `10ef540368fb2bec8d6dbf2c118b5d1afc734f4867d034107047e1c442507090`.

Imports locaux : —.

<a id="script-e296a9bdd31c430c"></a>
### `src/harness/files/execution.py`

Provenance : produit. Empreinte : `a974ffd4967ce88efe055e9761f6071edb6db57d367d0f5813e8ba778f3c16ff`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 85).

<a id="script-ebfe4e2bf7cd0b68"></a>
### `src/harness/files/io.py`

Provenance : produit. Empreinte : `4092a43f7786c8a1a1e0b4123872848f1a648121694f82ee708fc54fe6f1bd13`.

Imports locaux : [src/harness/files/dependencies.py](#script-7a7f87bb4db82857)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8).

Appels via imports résolus : [src/harness/files/dependencies.py](#script-7a7f87bb4db82857)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8).

<a id="script-9b19cb3d45afa6b9"></a>
### `src/harness/files/paths.py`

Provenance : produit. Empreinte : `4ae63ec95057bead06bc50a23786f779a7ef58b7797d85b1dc6522c85db10c36`.

Imports locaux : [src/harness/files/errors.py](#script-53681b4cb9310eb3).

<a id="script-75bf2355e5a2cd49"></a>
### `src/harness/files/service.py`

Provenance : produit. Empreinte : `7d875857e01772efa8343d029aa9f3362e46527b3f46b99686f5fc80b132575d`.

Imports locaux : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/execution.py](#script-e296a9bdd31c430c)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

Appels via imports résolus : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/execution.py](#script-e296a9bdd31c430c)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/results/query_errors.py](#script-9a1889c7e66c44ab).

<a id="script-896097b16ce0e019"></a>
### `src/harness/files/tabular.py`

Provenance : produit. Empreinte : `4f5d8e1378d72720b35bcfb6f38502fd0b2873e159e87add334f89fecff45c09`.

Imports locaux : [src/harness/files/errors.py](#script-53681b4cb9310eb3).

Appels via imports résolus : [src/harness/files/errors.py](#script-53681b4cb9310eb3).

<a id="script-34947fd73708b2d8"></a>
### `src/harness/files/workbook_style.py`

Provenance : produit. Empreinte : `e33d67a0b49fdc59d2a6a0d83334ab10ca1a905c69cde0c513e78a72336cb913`.

Imports locaux : [src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

Appels via imports résolus : [src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

## src/harness/graph

<a id="script-2154e57fcca6e200"></a>
### `src/harness/graph/__init__.py`

Provenance : produit. Empreinte : `756dbe521c203deaf3f9f65938feecd76dcdcbfc92be6e29a1652ac63441eab8`.

Imports locaux : [src/harness/graph/generations.py](#script-aed7d096c496bf68)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/graph/store.py](#script-119a56e3de4c70c3).

<a id="script-aed7d096c496bf68"></a>
### `src/harness/graph/generations.py`

Provenance : produit. Empreinte : `bb93383358e2db4a87efa961d2ac06f50dae71e874214cb37bc1fd6f58e94b5f`.

Imports locaux : [src/harness/graph/models.py](#script-4a7e315b7cb90096).

Appels via imports résolus : [src/harness/graph/models.py](#script-4a7e315b7cb90096).

<a id="script-4a7e315b7cb90096"></a>
### `src/harness/graph/models.py`

Provenance : produit. Empreinte : `ece8b0cc65be719264ecf3f16e49b716333d6ff9df846ec9e90e53c77d089feb`.

Imports locaux : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

Appels via imports résolus : [src/harness/graph/signals.py](#script-2d09b38dd2f29221).

<a id="script-2d09b38dd2f29221"></a>
### `src/harness/graph/signals.py`

Provenance : produit. Empreinte : `c687bd43a78b3ee7888b78bb18ba5a54fc7a698991119ae7aef7ca0d91ad48e5`.

Imports locaux : —.

<a id="script-119a56e3de4c70c3"></a>
### `src/harness/graph/store.py`

Provenance : produit. Empreinte : `ce89c4d2b2c3ce53d2fce427d8ecb2b8dfb60784d9828b6a57916d0f84c00c0f`.

Imports locaux : [src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/graph/generations.py](#script-aed7d096c496bf68)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

Appels via imports résolus : [src/harness/graph/generations.py](#script-aed7d096c496bf68)<br>[src/harness/graph/models.py](#script-4a7e315b7cb90096)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

## src/harness/knowledge

<a id="script-a4b81b2445ffc0c2"></a>
### `src/harness/knowledge/__init__.py`

Provenance : produit. Empreinte : `3fd9e94a16a176be7c333984442ef4e5de9b844da14a2dd876e098a62bab520c`.

Imports locaux : [src/harness/knowledge/adapters.py](#script-412e26110f8b2fbd)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/policies.py](#script-59b72975147d15f1)<br>[src/harness/knowledge/schema.py](#script-18976a91ffc647ed)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b).

<a id="script-412e26110f8b2fbd"></a>
### `src/harness/knowledge/adapters.py`

Provenance : produit. Empreinte : `f8efedf3058386ff9cdc6020d25782b1613e9b837e94c4cdf73be0f946c67a63`.

Imports locaux : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

Appels via imports résolus : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

<a id="script-4287d02cd509f545"></a>
### `src/harness/knowledge/annotation_store.py`

Provenance : produit. Empreinte : `67e5458b4786ccaaf14ae65ba3b4b9ab663060aa849c73b87a1b560659852ed5`.

Imports locaux : [src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

Appels via imports résolus : [src/harness/data/search.py](#script-29e2afee66e0b5b5)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

<a id="script-d7426abb0182975f"></a>
### `src/harness/knowledge/assistance.py`

Provenance : produit. Empreinte : `4c7c7b18165b7d47f35c27a52795331e3cc3937bb6d183ca613b4beb05437a19`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/business_text.py](#script-bb9c5dfca2ef54c6)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-bb9c5dfca2ef54c6"></a>
### `src/harness/knowledge/business_text.py`

Provenance : produit. Empreinte : `f4e02ef9c3340983478579579cbe19b63e76fddbf7f9c1130c576bfd67fb6b3e`.

Imports locaux : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

<a id="script-22c2808d157185ff"></a>
### `src/harness/knowledge/cardinality.py`

Provenance : produit. Empreinte : `62649c1e2605c6e65dced88227ae221c8af40f96b7a5697b7d0a1600e8e54cce`.

Imports locaux : [src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-ba29188ef1e2bd24"></a>
### `src/harness/knowledge/comparison.py`

Provenance : produit. Empreinte : `d423877529751e9c0ecae3f3a7558de57b9e49b7e3c2f711241a4aac1124eb56`.

Imports locaux : [src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887).

Appels via imports résolus : [src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887).

<a id="script-e2296b9c960c3f8e"></a>
### `src/harness/knowledge/context.py`

Provenance : produit. Empreinte : `dfc5b5de896d1c76e37e6399f9ff4c8b39bf6f87b42448a0507ed02ad290fe88`.

Imports locaux : —.

<a id="script-2d2da87dee9a268b"></a>
### `src/harness/knowledge/identity.py`

Provenance : produit. Empreinte : `b7969b3ddcd00f11510b83ebcacdbbbef6aa9870166c34ea09ec6776700aa0ef`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-31546b7d9088ba5e"></a>
### `src/harness/knowledge/join_store.py`

Provenance : produit. Empreinte : `382be8b8222d81e4a8be21ad82afd8d46d87dd4de5f1b34498046c89a6d12492`.

Imports locaux : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

<a id="script-d12c92d21ec6014e"></a>
### `src/harness/knowledge/migration.py`

Provenance : produit. Empreinte : `ab397de67c2fec41c64d019b1882e808c320f071dcf76c732fc930ce7078eed0`.

Imports locaux : [src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/data/relation_compatibility.py](#script-37f0f92280188e3d)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-59b72975147d15f1"></a>
### `src/harness/knowledge/policies.py`

Provenance : produit. Empreinte : `f812be0b9ef701c0a192efcc63a27c788e7293aee9d7cda504264f699e57584b`.

Imports locaux : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

Appels via imports résolus : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

<a id="script-1311229f47970172"></a>
### `src/harness/knowledge/retention.py`

Provenance : produit. Empreinte : `bc3ce63d9c58ed696592f926d90aaabc990bb7338cc8490263c1df7e2ea76468`.

Imports locaux : [src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b).

Appels via imports résolus : [src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b).

<a id="script-18976a91ffc647ed"></a>
### `src/harness/knowledge/schema.py`

Provenance : produit. Empreinte : `bb6154696b4db9d2ce62ee2127354c3437dbb3badf40c66dcfc0f14951f00edd`.

Imports locaux : —.

<a id="script-2879c2be9e3c7887"></a>
### `src/harness/knowledge/scopes.py`

Provenance : produit. Empreinte : `dcecd1cbc76924b4b5e6ae2cf3726ae339106d3e0227eef9c8d71db61d46717e`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0)<br>[src/harness/relations/schema.py](#script-9bf92c81c1ac749e).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0)<br>[src/harness/relations/schema.py](#script-9bf92c81c1ac749e).

<a id="script-ba24d2db26fe214b"></a>
### `src/harness/knowledge/service.py`

Provenance : produit. Empreinte : `700a81fcdf948f9b5999c480945cef97dad17f8a8c11ddeae441c01e57524cb0`.

Imports locaux : [src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/business_text.py](#script-bb9c5dfca2ef54c6)<br>[src/harness/knowledge/cardinality.py](#script-22c2808d157185ff)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/migration.py](#script-d12c92d21ec6014e)<br>[src/harness/knowledge/retention.py](#script-1311229f47970172)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/data/annotations.py](#script-bf4fa2715e129fc7)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/business_text.py](#script-bb9c5dfca2ef54c6)<br>[src/harness/knowledge/cardinality.py](#script-22c2808d157185ff)<br>[src/harness/knowledge/comparison.py](#script-ba29188ef1e2bd24)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/knowledge/migration.py](#script-d12c92d21ec6014e)<br>[src/harness/knowledge/retention.py](#script-1311229f47970172)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

## src/harness/models

<a id="script-8345112dd838a8fc"></a>
### `src/harness/models/__init__.py`

Provenance : produit. Empreinte : `8b8fd7acc68c24c94955ce45e4c825781fa293635422a6459fc0833cb8f51e0a`.

Imports locaux : [src/harness/models/agent.py](#script-8b33924d0c733535)<br>[src/harness/models/base.py](#script-78c4fdd86a47123a)<br>[src/harness/models/http.py](#script-00e193f65ec68d34).

<a id="script-8b33924d0c733535"></a>
### `src/harness/models/agent.py`

Provenance : produit. Empreinte : `a1272eac01c8e3e7e99554d5ae0a055acd9f9f201477ecba1ac4e0ffe3989e97`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/models/base.py](#script-78c4fdd86a47123a)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-78c4fdd86a47123a"></a>
### `src/harness/models/base.py`

Provenance : produit. Empreinte : `f24ae0cfc5116e6ca8c347d69beea1455509fade7b716d04d8313069cdf50e01`.

Imports locaux : —.

<a id="script-00e193f65ec68d34"></a>
### `src/harness/models/http.py`

Provenance : produit. Empreinte : `77f1fbba8eab196ff56c8dc9ba9ad8ba767f94a7ff1171bc31b294d4b2432765`.

Imports locaux : [src/harness/models/base.py](#script-78c4fdd86a47123a).

Appels via imports résolus : [src/harness/models/base.py](#script-78c4fdd86a47123a).

## src/harness/persistence

<a id="script-9d67297dea3a47cd"></a>
### `src/harness/persistence/__init__.py`

Provenance : produit. Empreinte : `58cf367b29072b617e26b70659796eeedc79845a42a371a7b0cb4a09584d57a7`.

Imports locaux : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/settings.py](#script-7420b7d633da6d15).

<a id="script-41019697820e62e3"></a>
### `src/harness/persistence/__main__.py`

Provenance : produit. Empreinte : `f8f73721e9781ca7d3856fc7ef63c7e605c46ef3fcdb7cc0a2d136f54c4fe5a9`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/migrations.py](#script-50694997e40c1ec0)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/migrations.py](#script-50694997e40c1ec0)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

<a id="script-d63def4ab545b456"></a>
### `src/harness/persistence/alembic/__init__.py`

Provenance : produit. Empreinte : `ec387796abb2cf27f455691a562856be100c9d827665d871653f3662d2c8cf36`.

Imports locaux : —.

<a id="script-87db39c9b2bf17dd"></a>
### `src/harness/persistence/alembic/env.py`

Provenance : produit. Empreinte : `7943408f0b6f5e98524b5868f0208133189bb7f1dbd2cccc079c3e9c5b82b19b`.

Imports locaux : —.

<a id="script-c9bb2fdcf3a2d84d"></a>
### `src/harness/persistence/alembic/fence_0003.py`

Provenance : produit. Empreinte : `320a674f642910c6c6f6fb3bc952d65ce121527920c06c4520d063c14a68c917`.

Imports locaux : —.

<a id="script-379275b21b34c5e2"></a>
### `src/harness/persistence/alembic/fence_0004.py`

Provenance : produit. Empreinte : `15383cad00a2e1ee8a5e4fe8fce7cc003bd14ac0bd84858463113c41ba8222c0`.

Imports locaux : —.

<a id="script-5bab370fa8f29307"></a>
### `src/harness/persistence/alembic/fence_0005.py`

Provenance : produit. Empreinte : `e43aa56c476a49422dc4331249710564745fd24fb973a4133e7cb2ded6789ae6`.

Imports locaux : —.

<a id="script-b9b6002b3ceeee17"></a>
### `src/harness/persistence/alembic/fence_0006.py`

Provenance : produit. Empreinte : `0985d1209de899fc9e97bbd9ebdb2a85919f00ec80cf7a8363bd95dbf925e1ea`.

Imports locaux : —.

<a id="script-c5366e15285de622"></a>
### `src/harness/persistence/alembic/fence_0007.py`

Provenance : produit. Empreinte : `d3fa1512d5131e772cac7555ae1362bbb874c4ea536b1aa4bc5a3cd4c0bdcada`.

Imports locaux : —.

<a id="script-c43731def3053d77"></a>
### `src/harness/persistence/alembic/fence_0008.py`

Provenance : produit. Empreinte : `8acd8d538e79c850969b2a1ba07117cda2d20ae9c053db29681b97f1fd7a5e01`.

Imports locaux : —.

<a id="script-12c43277b5c1abe3"></a>
### `src/harness/persistence/alembic/functions_0001.py`

Provenance : produit. Empreinte : `3e931ba3b6e9ad8e4e4858b5e9646fb9737f283819781c7cf6695508bf910e55`.

Imports locaux : —.

<a id="script-d40cc58cb1650971"></a>
### `src/harness/persistence/alembic/identity_0008.py`

Provenance : produit. Empreinte : `779f0de6c488f75c4786f1a1c853d89c633a0a5035ec062942c990178e9fafdd`.

Imports locaux : [src/harness/persistence/alembic/fence_0008.py](#script-c43731def3053d77)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0008.py](#script-c43731def3053d77)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-9472b5f827312641"></a>
### `src/harness/persistence/alembic/industrialization_0003.py`

Provenance : produit. Empreinte : `b909b485e455e884e51359d80ce4c421b24340f8f64033ec2e9c816bbcf3a86d`.

Imports locaux : [src/harness/persistence/alembic/fence_0003.py](#script-c9bb2fdcf3a2d84d)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0003.py](#script-c9bb2fdcf3a2d84d)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-64324f0e5da5b8d8"></a>
### `src/harness/persistence/alembic/maintenance_0004.py`

Provenance : produit. Empreinte : `762c5c4639df4431f38b434b2e14f821d44d88a7c5187a9ef5d45a5337374517`.

Imports locaux : [src/harness/persistence/alembic/fence_0004.py](#script-379275b21b34c5e2)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0004.py](#script-379275b21b34c5e2)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4).

<a id="script-6beb106908be1b97"></a>
### `src/harness/persistence/alembic/policies_0002.py`

Provenance : produit. Empreinte : `3916cd0cfe0a0db38d620eb2ae3c9d097aafc690ef2f1bbabba84917ae1f45e0`.

Imports locaux : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

Appels via imports résolus : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2).

<a id="script-9ab1de2b893a924d"></a>
### `src/harness/persistence/alembic/policies_0003.py`

Provenance : produit. Empreinte : `128f67e0900dfffe295f598aa88a17b299785d4e0756edef7a1386c734a5edd9`.

Imports locaux : —.

<a id="script-12369e7c023d443e"></a>
### `src/harness/persistence/alembic/retention_0007.py`

Provenance : produit. Empreinte : `17b2e059d5628dff8f71a7cf23db3198f8a283d5148dbb40e55ab2903a4d3ebc`.

Imports locaux : [src/harness/persistence/alembic/fence_0007.py](#script-c5366e15285de622)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0007.py](#script-c5366e15285de622)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-977a8038da617765"></a>
### `src/harness/persistence/alembic/synergy_0006.py`

Provenance : produit. Empreinte : `0bbad9b53de8f17be24cfad919c97a32e4bfef3a1de373a277abe5e8c41e1000`.

Imports locaux : [src/harness/persistence/alembic/fence_0006.py](#script-b9b6002b3ceeee17)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0006.py](#script-b9b6002b3ceeee17)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-713de594a656fee1"></a>
### `src/harness/persistence/alembic/versions/0001_state_baseline.py`

Provenance : produit. Empreinte : `facd8b5ffdcd3600e6f5a87fe3d4b485e27598b01a81f449ccc049ab75fe4aac`.

Imports locaux : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

Appels via imports résolus : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

<a id="script-975a19290969df1a"></a>
### `src/harness/persistence/alembic/versions/0002_state_contracts.py`

Provenance : produit. Empreinte : `eeb7ca79b374e8c55ea6c3c0452c546e7f95fd703f7e9b6255df8491c436d139`.

Imports locaux : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

Appels via imports résolus : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

<a id="script-110f33c814eb377f"></a>
### `src/harness/persistence/alembic/versions/0003_product_industrialization.py`

Provenance : produit. Empreinte : `bdb03976e30548178d60d6812ac7e16899c7dffcb1e5af23a441d9567d193cda`.

Imports locaux : [src/harness/persistence/alembic/industrialization_0003.py](#script-9472b5f827312641).

Appels via imports résolus : [src/harness/persistence/alembic/industrialization_0003.py](#script-9472b5f827312641).

<a id="script-4e35dd25741677a0"></a>
### `src/harness/persistence/alembic/versions/0004_catalog_maintenance.py`

Provenance : produit. Empreinte : `27296fc3b2b607a3386177e61987b446d869ad538e6bcee68c8ae738c042dd83`.

Imports locaux : [src/harness/persistence/alembic/maintenance_0004.py](#script-64324f0e5da5b8d8).

Appels via imports résolus : [src/harness/persistence/alembic/maintenance_0004.py](#script-64324f0e5da5b8d8).

<a id="script-2c5539fdf42f0475"></a>
### `src/harness/persistence/alembic/versions/0005_conversation_artifacts.py`

Provenance : produit. Empreinte : `2b9e8b04bce6daef72883990c51039250107a2208f5098e1ba34d9daee367645`.

Imports locaux : [src/harness/persistence/alembic/fence_0005.py](#script-5bab370fa8f29307)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/alembic/fence_0005.py](#script-5bab370fa8f29307)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-f77c9852b805f19f"></a>
### `src/harness/persistence/alembic/versions/0006_module_synergy.py`

Provenance : produit. Empreinte : `6979fd6e4a86726d1aef11f1c67ed182fb4ec6ed5dd09a0d245adef46b1325ca`.

Imports locaux : [src/harness/persistence/alembic/synergy_0006.py](#script-977a8038da617765).

Appels via imports résolus : [src/harness/persistence/alembic/synergy_0006.py](#script-977a8038da617765).

<a id="script-3c8f29164f29e60a"></a>
### `src/harness/persistence/alembic/versions/0007_knowledge_retention.py`

Provenance : produit. Empreinte : `34cd80a2e5ed05a4235e8eb9c0bea53e77198b17a6e98459c58ed92da4f3bebd`.

Imports locaux : [src/harness/persistence/alembic/retention_0007.py](#script-12369e7c023d443e).

Appels via imports résolus : [src/harness/persistence/alembic/retention_0007.py](#script-12369e7c023d443e).

<a id="script-7c937ab6f7b8a7f9"></a>
### `src/harness/persistence/alembic/versions/0008_product_identity.py`

Provenance : produit. Empreinte : `5a6dae3a7b9036836704d51ce1eb65b0ffe4269f1002097bc666e2259ee7d480`.

Imports locaux : [src/harness/persistence/alembic/identity_0008.py](#script-d40cc58cb1650971).

Appels via imports résolus : [src/harness/persistence/alembic/identity_0008.py](#script-d40cc58cb1650971).

<a id="script-b41a9e64613def33"></a>
### `src/harness/persistence/alembic/versions/__init__.py`

Provenance : produit. Empreinte : `a04015727b7b3a18a95a90769fee1a35ba99ad17ce54d2f1fd4c8a895ada4901`.

Imports locaux : —.

<a id="script-3dc10106491317a7"></a>
### `src/harness/persistence/backup.py`

Provenance : produit. Empreinte : `d99ac44db87fbf761d8782191714d30690c93d1a2e1e9935cd90479f0c6d8da6`.

Imports locaux : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 524), `subprocess.run` (ligne 572), `subprocess.run` (ligne 878), `subprocess.run` (ligne 910).

<a id="script-9f4f4d3a9ebfcca1"></a>
### `src/harness/persistence/broker.py`

Provenance : produit. Empreinte : `f8f1560c6b44595a39b871e0d0bdaf6a5ee155fff6a5acfcf6229f57cbdb98b7`.

Imports locaux : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/settings.py](#script-7420b7d633da6d15).

Appels via imports résolus : [src/harness/compat/query_broker.py](#script-92e8aba3a32f4562)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/settings.py](#script-7420b7d633da6d15).

Frontières à résoudre à l’exécution : `socket.socket` (ligne 96).

<a id="script-70c236b5b9d8dd8d"></a>
### `src/harness/persistence/catalog_backup.py`

Provenance : produit. Empreinte : `82f9cbdc41158eb6802b5436bc00b0b072604bd55696ad58a5c515676d5f52f4`.

Imports locaux : —.

<a id="script-5d59b68625cec3e2"></a>
### `src/harness/persistence/connection.py`

Provenance : produit. Empreinte : `5f1f0afa1a1651565925c45e5710a06157f60e89ac696c9c6b77a8b87ed19f5b`.

Imports locaux : [src/harness/persistence/alembic/functions_0001.py](#script-12c43277b5c1abe3)<br>[src/harness/persistence/broker.py](#script-9f4f4d3a9ebfcca1)<br>[src/harness/persistence/dialect.py](#script-b059eab69e0e26f5)<br>[src/harness/persistence/engines.py](#script-917229c937674d51)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/persistence/settings.py](#script-7420b7d633da6d15)<br>[src/harness/persistence/sqlite_core.py](#script-81adc4bbdb530f86)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

Appels via imports résolus : [src/harness/persistence/broker.py](#script-9f4f4d3a9ebfcca1)<br>[src/harness/persistence/dialect.py](#script-b059eab69e0e26f5)<br>[src/harness/persistence/engines.py](#script-917229c937674d51)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/persistence/settings.py](#script-7420b7d633da6d15)<br>[src/harness/persistence/sqlite_core.py](#script-81adc4bbdb530f86)<br>[src/harness/persistence/sqlite_revisions.py](#script-038e11ec1cabc280).

<a id="script-b059eab69e0e26f5"></a>
### `src/harness/persistence/dialect.py`

Provenance : produit. Empreinte : `a2edc361ca83f91b382f561a9479a1fb3bfd8b3110ce012fff7a9cc4f4e0a2fe`.

Imports locaux : —.

<a id="script-917229c937674d51"></a>
### `src/harness/persistence/engines.py`

Provenance : produit. Empreinte : `0042f9995ca9a8d73a4cee77cc1678e27ec1fd178106b911dce216be9ff5c078`.

Imports locaux : —.

<a id="script-a9b1377d12a53395"></a>
### `src/harness/persistence/etl_snapshot_schema.py`

Provenance : produit. Empreinte : `fc5d45ce76cffbcc07d23c13a12c6b933742561964fa97b87014863190437f8c`.

Imports locaux : —.

<a id="script-f249549481d3bcaf"></a>
### `src/harness/persistence/industrialization.py`

Provenance : produit. Empreinte : `31cf9b91065c6c5573c6e33398f346d94affe3abc901db8389017fa62a3e3d0f`.

Imports locaux : [src/harness/persistence/alembic/industrialization_0003.py](#script-9472b5f827312641).

<a id="script-3a6cefce278d2b5b"></a>
### `src/harness/persistence/inspection.py`

Provenance : produit. Empreinte : `78a2e0849e3ea673d456ebe6c6e1c21ca75ef27b1ae7927fc6f493071abb3093`.

Imports locaux : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd).

<a id="script-50694997e40c1ec0"></a>
### `src/harness/persistence/migrations.py`

Provenance : produit. Empreinte : `91540e6e059995f61a7873f4f4596463ed797d21fb14a4133ca72d57d4bb7c3d`.

Imports locaux : [src/harness/analysis/settings.py](#script-45511a87a18cf041)<br>[src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f)<br>[src/harness/knowledge/annotation_store.py](#script-4287d02cd509f545)<br>[src/harness/knowledge/join_store.py](#script-31546b7d9088ba5e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/etl_snapshot_schema.py](#script-a9b1377d12a53395)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/data/catalog_index.py](#script-026f7e08ea57dd2f)<br>[src/harness/knowledge/annotation_store.py](#script-4287d02cd509f545)<br>[src/harness/knowledge/join_store.py](#script-31546b7d9088ba5e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/etl_snapshot_schema.py](#script-a9b1377d12a53395)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

<a id="script-5ab272ae9996c9d6"></a>
### `src/harness/persistence/retry.py`

Provenance : produit. Empreinte : `352b82e632a81aadb86f0e31672e8db77fc294eb6207e1615ac0f618cc0c3108`.

Imports locaux : —.

<a id="script-8d9f7cb52037fe41"></a>
### `src/harness/persistence/revisions.py`

Provenance : produit. Empreinte : `7b1c9f88a96d3410b3f2a353200dcfccf0316f09a78d586a61f2038246634880`.

Imports locaux : [src/harness/persistence/alembic/functions_0001.py](#script-12c43277b5c1abe3)<br>[src/harness/persistence/alembic/maintenance_0004.py](#script-64324f0e5da5b8d8)<br>[src/harness/persistence/alembic/policies_0002.py](#script-6beb106908be1b97)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/industrialization.py](#script-f249549481d3bcaf).

Appels via imports résolus : [src/harness/persistence/alembic/functions_0001.py](#script-12c43277b5c1abe3)<br>[src/harness/persistence/alembic/maintenance_0004.py](#script-64324f0e5da5b8d8)<br>[src/harness/persistence/alembic/policies_0002.py](#script-6beb106908be1b97)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/industrialization.py](#script-f249549481d3bcaf).

<a id="script-9a35db558bc3b1b4"></a>
### `src/harness/persistence/security.py`

Provenance : produit. Empreinte : `e33e36b8cf09cdb1d23b78f13b9836e2fbd1c77a8fe8fcd5c9d0b6eeaf6d90d1`.

Imports locaux : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

<a id="script-7420b7d633da6d15"></a>
### `src/harness/persistence/settings.py`

Provenance : produit. Empreinte : `5aeaaaeec0cdbf5477e8ab6aa96b923cf4854aa0833aeaddeaa2e7c9eb104742`.

Imports locaux : —.

<a id="script-81adc4bbdb530f86"></a>
### `src/harness/persistence/sqlite_core.py`

Provenance : produit. Empreinte : `0788176e94ee1bceac64fac74e82e480855cdc19c9d563d057f76b22e28c520b`.

Imports locaux : [src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4).

<a id="script-038e11ec1cabc280"></a>
### `src/harness/persistence/sqlite_revisions.py`

Provenance : produit. Empreinte : `3a52781ef73482d601a618daef330d552a0d1cf5e4694f162aab1eacca35c72b`.

Imports locaux : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

Appels via imports résolus : [src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41).

## src/harness/plugins

<a id="script-74d89358e807e122"></a>
### `src/harness/plugins/__init__.py`

Provenance : produit. Empreinte : `00f83487cd24a7046b1e825c9059f983d7a28fa0d03a8e807cac9bb6eca7cfbc`.

Imports locaux : —.

<a id="script-fa8508ea2d60a458"></a>
### `src/harness/plugins/evidence.py`

Provenance : produit. Empreinte : `1670ac5ff1c2495d8d5e22148eb2e16805e01fd2967772480fecb1959f32d3b3`.

Imports locaux : [src/harness/assessment/__init__.py](#script-7ffe23e73da20708)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

Appels via imports résolus : [src/harness/assessment/__init__.py](#script-7ffe23e73da20708)<br>[src/harness/assessment/contracts.py](#script-97f136ffb4914e39)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-ee9f348bebb47deb"></a>
### `src/harness/plugins/repository.py`

Provenance : produit. Empreinte : `386b3bbda7441ddf15c430fe8cb4f735ba10af1ee0c9fed0ba22a185521403ea`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/semantics.py](#script-2c2f6b72db96fac7).

## src/harness/product

<a id="script-d65720b2cb881550"></a>
### `src/harness/product/__init__.py`

Provenance : produit. Empreinte : `5aced0c1296e77d70673a2c3ff55de1091442627a94c7ee52064d679b234026b`.

Imports locaux : —.

<a id="script-3ca750e469fbf007"></a>
### `src/harness/product/access_evaluation.py`

Provenance : produit. Empreinte : `e640b813a7be03934090c75e37b701eb194be37a81c4bc339dcb134be4235075`.

Imports locaux : [src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-50b4ee01e2031273"></a>
### `src/harness/product/admin_routes.py`

Provenance : produit. Empreinte : `48ed04535a107f81d314a7ca8905742901ee3ce9c593ebb4f4f2f42e1c1d0d60`.

Imports locaux : —.

<a id="script-252f7437ea701eea"></a>
### `src/harness/product/admin_service.py`

Provenance : produit. Empreinte : `4d168da6a1649f7e85b129e8f25b28585245bb215e3f2b3de066f2fb21428345`.

Imports locaux : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/industrial_permissions.py](#script-06031e6a8bc844e3)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/industrial_permissions.py](#script-06031e6a8bc844e3)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-dd9a3554840397c7"></a>
### `src/harness/product/analytical_contract.py`

Provenance : produit. Empreinte : `0b7148fbaa7d5baffe6c415c0e3c4e55e3b3a3d0a4f4b894f172e96ce421ea54`.

Imports locaux : [src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/temporal_entailment.py](#script-f1c35b3e883587ac)<br>[src/harness/results/file_relations.py](#script-3a480aca34078a65).

Appels via imports résolus : [src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/temporal_entailment.py](#script-f1c35b3e883587ac)<br>[src/harness/results/file_relations.py](#script-3a480aca34078a65).

<a id="script-1183a4cb9b0d08bc"></a>
### `src/harness/product/answer_publication.py`

Provenance : produit. Empreinte : `b0dd8a13b5960f5eaf38975dbf88aa4dc0489c3f8600771453dd43d1a1f716a5`.

Imports locaux : [src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a).

Appels via imports résolus : [src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a).

<a id="script-f852937910dfd32c"></a>
### `src/harness/product/api_codecs/__init__.py`

Provenance : produit. Empreinte : `bef2b15aabd485b6a77d60b7cc61d15a4043c54354a8fb5f6d944d8d2317fd53`.

Imports locaux : [src/harness/product/api_codecs/anthropic.py](#script-b37e3b4781210774)<br>[src/harness/product/api_codecs/base.py](#script-af108c9b57eebee9)<br>[src/harness/product/api_codecs/chat.py](#script-3b4e7efecd3cbed2)<br>[src/harness/product/api_codecs/responses.py](#script-4751fff49f320b44).

<a id="script-b37e3b4781210774"></a>
### `src/harness/product/api_codecs/anthropic.py`

Provenance : produit. Empreinte : `490614af333327c808fb48d38ca62fabd5109dccf27dbee1ad524932f9dbf2ec`.

Imports locaux : [src/harness/product/api_codecs/base.py](#script-af108c9b57eebee9)<br>[src/harness/product/api_turn.py](#script-bbd124309938c5d7).

Appels via imports résolus : [src/harness/product/api_turn.py](#script-bbd124309938c5d7).

<a id="script-af108c9b57eebee9"></a>
### `src/harness/product/api_codecs/base.py`

Provenance : produit. Empreinte : `e2e10db744ea6ecc62efc3a9d762ecb4130d1f4ba5e4a77d56588c3bda5a6ac3`.

Imports locaux : [src/harness/product/api_turn.py](#script-bbd124309938c5d7).

<a id="script-3b4e7efecd3cbed2"></a>
### `src/harness/product/api_codecs/chat.py`

Provenance : produit. Empreinte : `8d66b3ad60c5d83daa9f5ed4931d3b317d75f35219b0f3075b991dc97e3df804`.

Imports locaux : [src/harness/product/api_codecs/base.py](#script-af108c9b57eebee9)<br>[src/harness/product/api_turn.py](#script-bbd124309938c5d7).

Appels via imports résolus : [src/harness/product/api_turn.py](#script-bbd124309938c5d7).

<a id="script-4751fff49f320b44"></a>
### `src/harness/product/api_codecs/responses.py`

Provenance : produit. Empreinte : `fe435988aa276b2a61d9d51f9995954ae8ebf02231dbaa01a3eff6144e28d443`.

Imports locaux : [src/harness/product/api_codecs/base.py](#script-af108c9b57eebee9)<br>[src/harness/product/api_turn.py](#script-bbd124309938c5d7).

Appels via imports résolus : [src/harness/product/api_turn.py](#script-bbd124309938c5d7).

<a id="script-0c0ff31f8de1580d"></a>
### `src/harness/product/api_connections.py`

Provenance : produit. Empreinte : `c57e517e0316969e1d1b0fddf3852a4f2f8b286399d50f52402bf73d70d2b22c`.

Imports locaux : [src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/model_roster.py](#script-2eb2721f0853887d)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/model_roster.py](#script-2eb2721f0853887d)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-a2f2bd2574531207"></a>
### `src/harness/product/api_engine.py`

Provenance : produit. Empreinte : `41d68113e1ae4606eb43544b1799d1a75f11b6f83d4b1fb910ad0e1f557563cf`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/clients/knowledge.py](#script-5e78764b60097c7d)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/proofs.py](#script-81f9d371356f7be3)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/product/api_transport.py](#script-921d883f877b43b5)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/clients/knowledge.py](#script-5e78764b60097c7d)<br>[src/harness/clients/proofs.py](#script-81f9d371356f7be3)<br>[src/harness/clients/workflows.py](#script-3b70d57c63cd0ba4)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/product/api_transport.py](#script-921d883f877b43b5)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08).

Frontières à résoudre à l’exécution : `httpx.AsyncClient` (ligne 70), `httpx.Timeout` (ligne 72).

<a id="script-39fa81ff610b3dd8"></a>
### `src/harness/product/api_schema.py`

Provenance : produit. Empreinte : `2110ecd969fcb3047dd5bec39f3746c92efbd92cae0c1b9a7f424a5ccf0a06a2`.

Imports locaux : [src/harness/product/admin_routes.py](#script-50b4ee01e2031273)<br>[src/harness/product/collaboration_routes.py](#script-34b7a98d60345380)<br>[src/harness/product/document_routes.py](#script-fac137f22a197d7e)<br>[src/harness/product/identity_routes.py](#script-298ed49f89d8e33d)<br>[src/harness/product/knowledge_routes.py](#script-6f224318d10fd275)<br>[src/harness/product/local_login.py](#script-82091241eed5ae60)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654)<br>[src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/object_reference_routes.py](#script-cb0a1f670d11f74f)<br>[src/harness/product/provider_routes.py](#script-58b22a12064f728a).

Appels via imports résolus : [src/harness/product/admin_routes.py](#script-50b4ee01e2031273)<br>[src/harness/product/knowledge_routes.py](#script-6f224318d10fd275).

<a id="script-921d883f877b43b5"></a>
### `src/harness/product/api_transport.py`

Provenance : produit. Empreinte : `781735cc4d641dda6d4477848dc6c1f24e5e08781db139d30c91b7b8ab6301c9`.

Imports locaux : [src/harness/product/api_codecs/__init__.py](#script-f852937910dfd32c)<br>[src/harness/product/api_codecs/anthropic.py](#script-b37e3b4781210774)<br>[src/harness/product/api_codecs/responses.py](#script-4751fff49f320b44)<br>[src/harness/product/api_turn.py](#script-bbd124309938c5d7)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/product/api_codecs/__init__.py](#script-f852937910dfd32c)<br>[src/harness/product/api_turn.py](#script-bbd124309938c5d7)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438).

Frontières à résoudre à l’exécution : `httpx.AsyncClient` (ligne 55).

<a id="script-bbd124309938c5d7"></a>
### `src/harness/product/api_turn.py`

Provenance : produit. Empreinte : `d81b56cfef667a44474efb18cd305eb92214493a1c65e24920527c94b1345391`.

Imports locaux : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-be92ec2907d59a9c"></a>
### `src/harness/product/app.py`

Provenance : produit. Empreinte : `2f40920e31c21c086835435427fde652b31b91d37beb387e206167b888074af9`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/product/admin_routes.py](#script-50b4ee01e2031273)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/auth_state.py](#script-f09aae85fefc874f)<br>[src/harness/product/background_jobs.py](#script-a90fefebe4a958fe)<br>[src/harness/product/catalog_maintenance.py](#script-765af7c6c0a2c385)<br>[src/harness/product/collaboration_routes.py](#script-34b7a98d60345380)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/dispatch.py](#script-ad1fd36c0618e5c9)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/document_routes.py](#script-fac137f22a197d7e)<br>[src/harness/product/event_collection.py](#script-401c7932b55c6f85)<br>[src/harness/product/event_notifications.py](#script-6594d7a93ca089c7)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/frontend_routes.py](#script-f4d698a3d09c8970)<br>[src/harness/product/http_security.py](#script-957eb68f576af5d5)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/identity_routes.py](#script-298ed49f89d8e33d)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/product/knowledge_routes.py](#script-6f224318d10fd275)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/local_login.py](#script-82091241eed5ae60)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654)<br>[src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/native_auth_jobs.py](#script-5c3b0eb909e49b52)<br>[src/harness/product/object_reference_routes.py](#script-cb0a1f670d11f74f)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/provider_routes.py](#script-58b22a12064f728a)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/source_identity.py](#script-081ac827aa2d5890)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/product/turn_execution.py](#script-6ef65e820f981fd6)<br>[src/harness/product/verification.py](#script-03c9467168e6dd0d)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/product/admin_routes.py](#script-50b4ee01e2031273)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/auth_state.py](#script-f09aae85fefc874f)<br>[src/harness/product/background_jobs.py](#script-a90fefebe4a958fe)<br>[src/harness/product/catalog_maintenance.py](#script-765af7c6c0a2c385)<br>[src/harness/product/collaboration_routes.py](#script-34b7a98d60345380)<br>[src/harness/product/dispatch.py](#script-ad1fd36c0618e5c9)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/document_routes.py](#script-fac137f22a197d7e)<br>[src/harness/product/event_collection.py](#script-401c7932b55c6f85)<br>[src/harness/product/event_notifications.py](#script-6594d7a93ca089c7)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/frontend_routes.py](#script-f4d698a3d09c8970)<br>[src/harness/product/http_security.py](#script-957eb68f576af5d5)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/identity_routes.py](#script-298ed49f89d8e33d)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/product/knowledge_routes.py](#script-6f224318d10fd275)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_auth_jobs.py](#script-5c3b0eb909e49b52)<br>[src/harness/product/object_reference_routes.py](#script-cb0a1f670d11f74f)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/provider_routes.py](#script-58b22a12064f728a)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/source_identity.py](#script-081ac827aa2d5890)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_execution.py](#script-6ef65e820f981fd6)<br>[src/harness/product/verification.py](#script-03c9467168e6dd0d)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-81826f6dffc94de2"></a>
### `src/harness/product/artifacts.py`

Provenance : produit. Empreinte : `cc2bf328e281bfe351ebbc65840cbebbfe989ab500223dea8a628bd1e16e7b68`.

Imports locaux : [src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-c269b32e648d56da"></a>
### `src/harness/product/auth.py`

Provenance : produit. Empreinte : `aa439c06ee239ed9f02fef834d62084f9be3eae011f71738fc500afe1953fdf3`.

Imports locaux : —.

<a id="script-f09aae85fefc874f"></a>
### `src/harness/product/auth_state.py`

Provenance : produit. Empreinte : `456d2c2a863723e31e83bc98acc9dd9b19e8a23f8b4b67d043fdd83014c10bf8`.

Imports locaux : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654).

<a id="script-a90fefebe4a958fe"></a>
### `src/harness/product/background_jobs.py`

Provenance : produit. Empreinte : `826b1f34442d03b4afff8a5d32e7862285ab4686d20af90ed7f8c95e8077dba0`.

Imports locaux : [src/harness/product/dispatch_repository.py](#script-27fbc3660fa7205e)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/product/dispatch_repository.py](#script-27fbc3660fa7205e)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-56ed9c11506fe520"></a>
### `src/harness/product/capability_pipeline.py`

Provenance : produit. Empreinte : `6ce6472c6205cd97dc5f219875a660ef6f0b4bdfe5031933637c9a207779895b`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/product/tool_methodology.py](#script-e59ad639cd1b17fa)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product/tool_methodology.py](#script-e59ad639cd1b17fa)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

<a id="script-765af7c6c0a2c385"></a>
### `src/harness/product/catalog_maintenance.py`

Provenance : produit. Empreinte : `4bf3ad69f8b3c3cb2ce5a653c2e8cf5b7ee02c3fb484e701a900ff72244036ad`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/file_delivery.py](#script-00f1cc4817fad3b1)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/file_delivery.py](#script-00f1cc4817fad3b1)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Frontières à résoudre à l’exécution : `self.process_factory.Process` (ligne 189).

<a id="script-5c3f1f6d69b28f31"></a>
### `src/harness/product/collaboration.py`

Provenance : produit. Empreinte : `0f6024272b61440ff3f5e4c444ce9bc0f749ba670865dd8297c7828269630df5`.

Imports locaux : [src/harness/product/permissions.py](#script-e7730dc912015398)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/permissions.py](#script-e7730dc912015398)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-34b7a98d60345380"></a>
### `src/harness/product/collaboration_routes.py`

Provenance : produit. Empreinte : `980478f7cc6f3fb93b913c474c742d6f1cfee3cfb7a9432acfb90432999d8b2a`.

Imports locaux : [src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-22c2678c8dd7f60a"></a>
### `src/harness/product/config.py`

Provenance : produit. Empreinte : `2172a8fe526ced26d07a9dde8e01fb6c337db33fe5f695d5ec04008154f9dfe7`.

Imports locaux : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2).

Appels via imports résolus : [src/harness/connectors/base.py](#script-dbe9309cfb2f0b34)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2).

<a id="script-07c3338c65540e10"></a>
### `src/harness/product/connector_templates.py`

Provenance : produit. Empreinte : `eb5cc99208f1e7bfc4902cb92342a3c3c52c75f45081c871b478fd87936eb728`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

<a id="script-f5ae7a91168391af"></a>
### `src/harness/product/context_history.py`

Provenance : produit. Empreinte : `a260b5ca1948a265374707ea76789d3a6f97876fcd18470b583feec392f57311`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/contracts.py](#script-f50c7a8587ab03bf)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/contracts.py](#script-f50c7a8587ab03bf)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-d06ed7993cc4da55"></a>
### `src/harness/product/context_recovery.py`

Provenance : produit. Empreinte : `b3637ef3041b9340b6f29da7d3e034ff0315a2bdfdc9078dfbb92f468aa9e136`.

Imports locaux : [src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

Appels via imports résolus : [src/harness/product/task_leases.py](#script-cec4cece999125dd).

<a id="script-499fe308e60d1535"></a>
### `src/harness/product/conversation_titles.py`

Provenance : produit. Empreinte : `ae891be7041e60a58a1f7845623a874f85bb3377a6767a4aabd574e993932808`.

Imports locaux : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-6499073f0607c207"></a>
### `src/harness/product/delegation_continuation.py`

Provenance : produit. Empreinte : `0bad0c5dcdac73ee931250c0b7f4b57206180886f7fd1db6c3a4e20b235f217a`.

Imports locaux : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-7d6bd50e77b621c8"></a>
### `src/harness/product/demo.py`

Provenance : produit. Empreinte : `4fe714b2b2546764ba8e77ff2d844decd724ff57749de12efe750de3ad2ba500`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/app.py](#script-be92ec2907d59a9c)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/app.py](#script-be92ec2907d59a9c)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Frontières à résoudre à l’exécution : `__import__` (ligne 215).

<a id="script-ad1fd36c0618e5c9"></a>
### `src/harness/product/dispatch.py`

Provenance : produit. Empreinte : `0e8d6e498558f25119300cf31b64dfc93c1f6afea1c34ae879afd2aa39493b8d`.

Imports locaux : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

Appels via imports résolus : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

<a id="script-27fbc3660fa7205e"></a>
### `src/harness/product/dispatch_repository.py`

Provenance : produit. Empreinte : `278171d34b2a96709a573740f70f9256dce4783713bf618bc898243adf2e7534`.

Imports locaux : —.

<a id="script-a974f86fa337119a"></a>
### `src/harness/product/document_outputs.py`

Provenance : produit. Empreinte : `c0f2fc68581658e31f4fe7e4c919655b6f5706ff94d93a6112f56be1e4ff4929`.

Imports locaux : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

Appels via imports résolus : [src/harness/compat/artifacts.py](#script-15ca16510cac60bb)<br>[src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

<a id="script-fac137f22a197d7e"></a>
### `src/harness/product/document_routes.py`

Provenance : produit. Empreinte : `8e0c11752414418dfbb7e5d66214228998935aa764559a9be1984396defd336f`.

Imports locaux : [src/harness/product/documents.py](#script-02dc6bdb61026bf5).

Appels via imports résolus : [src/harness/product/documents.py](#script-02dc6bdb61026bf5).

<a id="script-53e3687d1b458828"></a>
### `src/harness/product/documentation.py`

Provenance : produit. Empreinte : `e093b41cda1a68d76cb2fa800553b58783b31eaa384b60e2ad21637c08075543`.

Imports locaux : —.

<a id="script-02dc6bdb61026bf5"></a>
### `src/harness/product/documents.py`

Provenance : produit. Empreinte : `40cee7db028b8abe0bdf1d4f17f6632a724361d1955a3c0b834c799780ed1b34`.

Imports locaux : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/files/io.py](#script-ebfe4e2bf7cd0b68)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 627).

<a id="script-401c7932b55c6f85"></a>
### `src/harness/product/event_collection.py`

Provenance : produit. Empreinte : `1ff46e2c5b094bf56499646771a3d60dc74febb7cf5aa160d399d6eca98952f2`.

Imports locaux : [src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-6594d7a93ca089c7"></a>
### `src/harness/product/event_notifications.py`

Provenance : produit. Empreinte : `5fcfc3a5f80a577088f6263315548092c603d60c05fda89ed7bf753b0a57e98a`.

Imports locaux : —.

<a id="script-eddedd3286178620"></a>
### `src/harness/product/event_repository.py`

Provenance : produit. Empreinte : `9c839bba6fdb0389372e0b56f0b76b2dd1eefd402902afc5d2fcda6309b285aa`.

Imports locaux : —.

<a id="script-63719220e7af2f5e"></a>
### `src/harness/product/execution_errors.py`

Provenance : produit. Empreinte : `01680c005f7b1ba484ee6b8645e59636dcaef1f927dd284af927067ac54e94a7`.

Imports locaux : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-c62bedb586c69578"></a>
### `src/harness/product/file_antecedents.py`

Provenance : produit. Empreinte : `e83b12d692018f4019d4bcea8609091c884275e5e12243ce19be61c2efc5f2d6`.

Imports locaux : [src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

Appels via imports résolus : [src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

<a id="script-0195ec9e202f60e0"></a>
### `src/harness/product/file_relations.py`

Provenance : produit. Empreinte : `c22de61e6cf4e4fa9ab9d28cdea20e61fcefb83e7b8a873af170cf6f73449f7f`.

Imports locaux : [src/harness/results/file_relations.py](#script-3a480aca34078a65).

Appels via imports résolus : [src/harness/results/file_relations.py](#script-3a480aca34078a65).

<a id="script-936e1be1d107fdd3"></a>
### `src/harness/product/file_scope.py`

Provenance : produit. Empreinte : `3a6db296f765d63ec9beb878c08ee783252c0ad4647aca3545d2cea8aaeb5324`.

Imports locaux : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb).

Appels via imports résolus : [src/harness/compat/file_actions.py](#script-d0273953c89217b1)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/plugins/repository.py](#script-ee9f348bebb47deb).

<a id="script-2e8207e8a309a458"></a>
### `src/harness/product/file_subjects.py`

Provenance : produit. Empreinte : `0c8a0f39bf8733a1fb97c8d543d1190716b5765898bbe53dca6de4a9830c6fd3`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_antecedents.py](#script-c62bedb586c69578)<br>[src/harness/product/file_relations.py](#script-0195ec9e202f60e0)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_reuse.py](#script-48f64e9dadafefb5)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_antecedents.py](#script-c62bedb586c69578)<br>[src/harness/product/file_relations.py](#script-0195ec9e202f60e0)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_reuse.py](#script-48f64e9dadafefb5)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a).

<a id="script-5d2433177485c722"></a>
### `src/harness/product/frontend_catalog.py`

Provenance : produit. Empreinte : `0ef1562dc39ddbee3ef1a27f2bdc224709ba16750143ebbd15336c5db098a432`.

Imports locaux : [src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-0453f1b4e4dfd845"></a>
### `src/harness/product/frontend_context.py`

Provenance : produit. Empreinte : `8c77713aaa8a7e4ec20a9ece553e0741ae03ad3b81dcce514db350a027dbef56`.

Imports locaux : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-f4d698a3d09c8970"></a>
### `src/harness/product/frontend_routes.py`

Provenance : produit. Empreinte : `7b62c876fbe045281377e370b2a2725beda4584fc84f38d6f5fd4d0c5e8370c3`.

Imports locaux : [src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-b8bbb16508c5cbe4"></a>
### `src/harness/product/frontend_state.py`

Provenance : produit. Empreinte : `a6c990ab5e055e941f5af2200f2bf8865293a9ddfde926bf52f5bca0f459acc4`.

Imports locaux : [src/harness/product/conversation_titles.py](#script-499fe308e60d1535)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/conversation_titles.py](#script-499fe308e60d1535)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-7e3a316b287824bb"></a>
### `src/harness/product/frontend_usage.py`

Provenance : produit. Empreinte : `df476aeffc1fb4117857abd45080e3c658a3da241274b722e1532b5f25d71341`.

Imports locaux : [src/harness/product/frontend_context.py](#script-0453f1b4e4dfd845)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/frontend_context.py](#script-0453f1b4e4dfd845)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-c9c16eaf918ab289"></a>
### `src/harness/product/gateway.py`

Provenance : produit. Empreinte : `cf37a0b9756d5f932c27a5a3cb158ba66c3d02c5b222d95a0e49a2d4e040746b`.

Imports locaux : [src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/gateway_config.py](#script-839739568408aa19).

Appels via imports résolus : [src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/gateway_config.py](#script-839739568408aa19).

Frontières à résoudre à l’exécution : `os.execve` (ligne 85), `subprocess.run` (ligne 90).

<a id="script-839739568408aa19"></a>
### `src/harness/product/gateway_config.py`

Provenance : produit. Empreinte : `98215d6f1cff6ee86c893eaacfd370669d47cb9580e3870309511473b113755a`.

Imports locaux : —.

<a id="script-608c9b4b6e4c067d"></a>
### `src/harness/product/gateway_worker.py`

Provenance : produit. Empreinte : `6d67b874aa3af2b9b509009ff2efff527f646f34b80232866d604756c731ad22`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `httpx.Client` (ligne 17).

<a id="script-957eb68f576af5d5"></a>
### `src/harness/product/http_security.py`

Provenance : produit. Empreinte : `3ffac43cb97330d071333566bb441c233be4fb6a3bdaea6ff221e46e69cb2363`.

Imports locaux : —.

<a id="script-10c751780736bdb0"></a>
### `src/harness/product/identity.py`

Provenance : produit. Empreinte : `d25ab42cbd3c778e2b3d5629e59e6aad3e20875098c04ff910b3baba2f8a7f3f`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-1191cf892c171456"></a>
### `src/harness/product/identity_operator.py`

Provenance : produit. Empreinte : `8350d64db63c8a12ff48923586dc772a0d37b60a7cb6ce54edd2bc8006024139`.

Imports locaux : [src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/demo.py](#script-7d6bd50e77b621c8)<br>[src/harness/product/identity.py](#script-10c751780736bdb0)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-298ed49f89d8e33d"></a>
### `src/harness/product/identity_routes.py`

Provenance : produit. Empreinte : `4ce3aa4cb3e1c8f5310bf0ade0b47e2f5e3017e76aac7d27dfae24d3ca7ba60c`.

Imports locaux : [src/harness/product/models.py](#script-842373ac3a36986c).

<a id="script-06031e6a8bc844e3"></a>
### `src/harness/product/industrial_permissions.py`

Provenance : produit. Empreinte : `5203b6933b9f0d36a9ead1f2aab41f94c10b417e9d4c988684b6d9b2da1d1664`.

Imports locaux : —.

<a id="script-63ea014f5db37f33"></a>
### `src/harness/product/investigation_deliverables.py`

Provenance : produit. Empreinte : `8dec4a6e043ce9f74ee3b53aed8df2b95fe17daee2e99f10e11ab07dcca48d58`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

<a id="script-c2cfc2eadb4fb243"></a>
### `src/harness/product/investigation_execution.py`

Provenance : produit. Empreinte : `6566d85d29b39f9c491c942bce30dafc924873dab80442aedfb4fa3d99fd859e`.

Imports locaux : [src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

Appels via imports résolus : [src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

<a id="script-ced28912eeb80e16"></a>
### `src/harness/product/investigation_plan.py`

Provenance : produit. Empreinte : `bbbe44e4294fa1af1d946a57690c69e64acce535f51aafdd5fef6c247af7357c`.

Imports locaux : [src/harness/product/investigation_deliverables.py](#script-63ea014f5db37f33).

Appels via imports résolus : [src/harness/product/investigation_deliverables.py](#script-63ea014f5db37f33).

<a id="script-ffd4eb374076f44e"></a>
### `src/harness/product/knowledge_authority.py`

Provenance : produit. Empreinte : `de1acd3ad876088909974949f0a085628ecb1cc9e278c4a6ec88d81a4079a117`.

Imports locaux : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/context.py](#script-e2296b9c960c3f8e)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-a9e5751cfd300128"></a>
### `src/harness/product/knowledge_capabilities.py`

Provenance : produit. Empreinte : `3dde4be0dfd22acdf15406786d6f23e33ba377d2e1798be8a9690f125ab19cb7`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56).

<a id="script-06b0b9555f6bf92b"></a>
### `src/harness/product/knowledge_delivery.py`

Provenance : produit. Empreinte : `d689afec667e4b88dfd418ee3bcfe5f78eb047ef08fedae306f3baf19d7ae40b`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/scopes.py](#script-2879c2be9e3c7887).

<a id="script-bd88c29368e1186b"></a>
### `src/harness/product/knowledge_operator.py`

Provenance : produit. Empreinte : `7c9832f40056952e9f0703f9c972c9945ff190381243d6d4930273b022e35dd9`.

Imports locaux : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-d9d19e38450bff79"></a>
### `src/harness/product/knowledge_repair.py`

Provenance : produit. Empreinte : `161737486988215c7fbc9ada1f96654cbb70753e6bac6201eab6eb7ad7ed1dad`.

Imports locaux : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/service.py](#script-ba24d2db26fe214b)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-ae8e530e14f5a97c"></a>
### `src/harness/product/knowledge_reset.py`

Provenance : produit. Empreinte : `c02ee8aa5e0b2d376b9ddb2127f6f5c44f2ace7cf4ed36ea298066eec5fe1c09`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/persistence/sqlite_core.py](#script-81adc4bbdb530f86)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/sqlite_core.py](#script-81adc4bbdb530f86)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-90b37d81ae863538"></a>
### `src/harness/product/knowledge_reset_recovery.py`

Provenance : produit. Empreinte : `21038e9a04a589afeeb2a4558bf2e372fba64c16c318d814c745e2d3081d8081`.

Imports locaux : [src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/knowledge_reset.py](#script-ae8e530e14f5a97c)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/knowledge_reset.py](#script-ae8e530e14f5a97c)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-6f224318d10fd275"></a>
### `src/harness/product/knowledge_routes.py`

Provenance : produit. Empreinte : `cf138dac898e6d136991837ee999c57ef59ecc1868941ab9204fbc87d0ed2196`.

Imports locaux : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/models.py](#script-842373ac3a36986c).

Appels via imports résolus : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2).

<a id="script-726cfc275b9cd924"></a>
### `src/harness/product/lifecycle.py`

Provenance : produit. Empreinte : `4dfa29fa784fbfbb0d2f0cd2f8c756f33b135c88c8dae00e6eaa3482c42ff0d6`.

Imports locaux : —.

<a id="script-82091241eed5ae60"></a>
### `src/harness/product/local_login.py`

Provenance : produit. Empreinte : `265e327dcbdba96853049426d84e778747c57c79b384c84ea3a078c6b14e327e`.

Imports locaux : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654)<br>[src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/login.py](#script-8ce251ecb1d0b654).

<a id="script-8ce251ecb1d0b654"></a>
### `src/harness/product/login.py`

Provenance : produit. Empreinte : `75a3e5f15e05be0fea1f460885d9ee7823eea219571dffc97e561c122c3ec342`.

Imports locaux : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/models.py](#script-842373ac3a36986c).

Appels via imports résolus : [src/harness/product/auth.py](#script-c269b32e648d56da).

<a id="script-315172cf8a54fa0b"></a>
### `src/harness/product/methodology_annotations.py`

Provenance : produit. Empreinte : `ab1da20c13780c13827788164832fedf0b7352a52e7f52f6e96e50c9aa7b0a5d`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/compiler.py](#script-27a4c1f577a8674c).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/compiler.py](#script-27a4c1f577a8674c).

<a id="script-592b367773a843bd"></a>
### `src/harness/product/methodology_catalog_authority.py`

Provenance : produit. Empreinte : `fd7b1b279caee7dd193b1b80749bb48436139a5e510d7fcafbacd8d3ffbd9f1a`.

Imports locaux : [src/harness/data/catalog_assurance.py](#script-f9b9c703a1c301c9)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

Appels via imports résolus : [src/harness/data/catalog_assurance.py](#script-f9b9c703a1c301c9)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea).

<a id="script-a634faa857b98dea"></a>
### `src/harness/product/methodology_continuation.py`

Provenance : produit. Empreinte : `78dcffbf934df06399b35abb7458ee66b4eac333ec64e079d440d5d6c7487da9`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-9c5db529d60e7da6"></a>
### `src/harness/product/methodology_intent.py`

Provenance : produit. Empreinte : `bbe5799d7578653a6a6bd0d0c7ddaf317bcaeca9926e55b29e6c732e11ba27bb`.

Imports locaux : [src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_deliverables.py](#script-63ea014f5db37f33)<br>[src/harness/product/methodology_usage.py](#script-e687db997194dc1c)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_deliverables.py](#script-63ea014f5db37f33)<br>[src/harness/product/methodology_usage.py](#script-e687db997194dc1c)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-b94b76a473012039"></a>
### `src/harness/product/methodology_limits.py`

Provenance : produit. Empreinte : `359cf9ca70e9576b72df10375e0987af02a1868a79752633aef39fd0fc7b2ce7`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e).

<a id="script-637af7d0472ca864"></a>
### `src/harness/product/methodology_observations.py`

Provenance : produit. Empreinte : `769cd33da08ed451ddfb246cf9683dc2d8de4e81794099cf184cb918f0156a14`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/data/visibility.py](#script-56e2ff55331ac52e)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/connectors/contracts.py](#script-46af099eb10dc4ad)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/data/visibility.py](#script-56e2ff55331ac52e)<br>[src/harness/graph/signals.py](#script-2d09b38dd2f29221)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-48f64e9dadafefb5"></a>
### `src/harness/product/methodology_reuse.py`

Provenance : produit. Empreinte : `1fa2bd1451896e28fec643a182a1ff001949088c46b61b89e734afd21447ab4f`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7).

<a id="script-94bc7d0af42875ee"></a>
### `src/harness/product/methodology_review.py`

Provenance : produit. Empreinte : `b7b0ba224df070c2ccea15c74e6a4fbf77be4d947e73d00121cc03aaac9b3695`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_relations.py](#script-0195ec9e202f60e0)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_reuse.py](#script-48f64e9dadafefb5)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/methodology_usage.py](#script-e687db997194dc1c)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e)<br>[src/harness/product/verification_contract.py](#script-ea0c3532e24c1ed5)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/file_relations.py](#script-0195ec9e202f60e0)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_plan.py](#script-ced28912eeb80e16)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_reuse.py](#script-48f64e9dadafefb5)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/methodology_usage.py](#script-e687db997194dc1c)<br>[src/harness/product/relational_opportunities.py](#script-a660efe7fd06ba6e)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0)<br>[src/harness/relations/observations.py](#script-3bfb984794f258e5).

<a id="script-b2079d4096c0d6b0"></a>
### `src/harness/product/methodology_sql.py`

Provenance : produit. Empreinte : `3c451243df735aa381bf20a305f5d119d672b07b3a681c8544dc500753eb2418`.

Imports locaux : [src/harness/relations/observations.py](#script-3bfb984794f258e5).

<a id="script-e687db997194dc1c"></a>
### `src/harness/product/methodology_usage.py`

Provenance : produit. Empreinte : `69bf592f9356210a1e7211b9363d27dfad860005c557068fe1a476ed4e1ab228`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd).

<a id="script-2eb2721f0853887d"></a>
### `src/harness/product/model_roster.py`

Provenance : produit. Empreinte : `dba9d2c936400542362f0367c806ddf9ffd657d69688e22f74155a921e98f407`.

Imports locaux : —.

<a id="script-842373ac3a36986c"></a>
### `src/harness/product/models.py`

Provenance : produit. Empreinte : `755001fe4393a30f3d23185738f6645cdcd5b1458b9658604cc914574c44fec2`.

Imports locaux : —.

<a id="script-1dc6cd21f3e32211"></a>
### `src/harness/product/native_auth.py`

Provenance : produit. Empreinte : `9c1e3a3424ce6ed9762d5ac7cecc90f5c34531d6f6731f86818f55633f453d19`.

Imports locaux : [src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a).

Appels via imports résolus : [src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-5c3b0eb909e49b52"></a>
### `src/harness/product/native_auth_jobs.py`

Provenance : produit. Empreinte : `fb35ba1671d14f96c575ad74ad2f8d6ebf41469b906d9d6ca8ec107acf9d9b58`.

Imports locaux : [src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-ad46aa6be6a48466"></a>
### `src/harness/product/native_catalog.py`

Provenance : produit. Empreinte : `12ac86afc74c1e8489c4d752f404bf0e01eb1baf55d37f3ef31d7ad671956f09`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-7323879ea44bec31"></a>
### `src/harness/product/native_claude.py`

Provenance : produit. Empreinte : `fd634384cc482253b62110e8a13ed74da760652db37fcf9f3db2b84d680fe27a`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_catalog.py](#script-ad46aa6be6a48466)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/native_selection.py](#script-cd66a13b9041d404)<br>[src/harness/product/providers.py](#script-86997b5848f54b19).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_catalog.py](#script-ad46aa6be6a48466)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/native_selection.py](#script-cd66a13b9041d404)<br>[src/harness/product/providers.py](#script-86997b5848f54b19).

Frontières à résoudre à l’exécution : `asyncio.create_subprocess_exec` (ligne 105), `asyncio.create_subprocess_exec` (ligne 181).

<a id="script-3b60a7eddb5a5170"></a>
### `src/harness/product/native_claude_probe.py`

Provenance : produit. Empreinte : `139931e02f070e0e8ffab467708954eeb23758ad6fb7d5a723eae5cb06f37614`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_claude.py](#script-7323879ea44bec31)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 166).

<a id="script-4a105c5440396efb"></a>
### `src/harness/product/native_codex.py`

Provenance : produit. Empreinte : `77552b8b83653fc4a27eea376f63a4daeaab0e60acde7150a247aabc49d890e7`.

Imports locaux : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/policy.py](#script-ae533c4fc561eff0)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/frontend_context.py](#script-0453f1b4e4dfd845)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_catalog.py](#script-ad46aa6be6a48466)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_hooks.py](#script-4f1782a97a7ea5ce)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/native_selection.py](#script-cd66a13b9041d404)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/product/providers.py](#script-86997b5848f54b19).

Appels via imports résolus : [src/harness/clients/governed.py](#script-0986ede11d338b17)<br>[src/harness/clients/security.py](#script-51be9a37b7041988)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/delegation_continuation.py](#script-6499073f0607c207)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/frontend_context.py](#script-0453f1b4e4dfd845)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/native_catalog.py](#script-ad46aa6be6a48466)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/native_hooks.py](#script-4f1782a97a7ea5ce)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/native_selection.py](#script-cd66a13b9041d404)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/product/providers.py](#script-86997b5848f54b19).

<a id="script-8f024e4b3d3d5438"></a>
### `src/harness/product/native_events.py`

Provenance : produit. Empreinte : `611381197686a8eec335f27dec4d7f8f4814fead72c49ffc8f681d825235874a`.

Imports locaux : —.

<a id="script-4f1782a97a7ea5ce"></a>
### `src/harness/product/native_hooks.py`

Provenance : produit. Empreinte : `acab738f391a94e28ffb1b2bee330562005a4356b1612ec0e09c521e6d6f32ff`.

Imports locaux : [src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hook_receipts.py](#script-324120ccccc6d3ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/clients/hook_receipts.py](#script-324120ccccc6d3ff)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-95ce4cc7a2fd53e3"></a>
### `src/harness/product/native_login_dispatch.py`

Provenance : produit. Empreinte : `332b8608d0d69db570381042557cc079e7de83fbe16b374ec99dc41d09c47b6c`.

Imports locaux : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-9c9b7dfd6023b51b"></a>
### `src/harness/product/native_policy.py`

Provenance : produit. Empreinte : `c50fd30e14d5c1b55fb5204ad93276e793e96ba866515a341a97554242e4882e`.

Imports locaux : [src/harness/clients/security.py](#script-51be9a37b7041988).

Appels via imports résolus : [src/harness/clients/security.py](#script-51be9a37b7041988).

<a id="script-97a15d8b902d151e"></a>
### `src/harness/product/native_probe.py`

Provenance : produit. Empreinte : `7b783aaab0dbf010f0864e0fc91537e572d914c6c33d0d6279b6a544ef982002`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_hooks.py](#script-4f1782a97a7ea5ce)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_profile_cli.py](#script-32ae770803ccf11b)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_hooks.py](#script-4f1782a97a7ea5ce)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_profile_cli.py](#script-32ae770803ccf11b)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 172), `subprocess.run` (ligne 174).

<a id="script-b7b50c97d0fa319a"></a>
### `src/harness/product/native_process.py`

Provenance : produit. Empreinte : `a804770be66d7d1be8521ce967de00033f5e4ae5e555c5062a4cc4388c9afbfe`.

Imports locaux : [src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Frontières à résoudre à l’exécution : `asyncio.create_subprocess_exec` (ligne 92).

<a id="script-32ae770803ccf11b"></a>
### `src/harness/product/native_profile_cli.py`

Provenance : produit. Empreinte : `a279fa1d60a379dc4371d9ac3c391aa6949dc3e22bfb10431a908dc463e09649`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 55).

<a id="script-acd59be92196c2c1"></a>
### `src/harness/product/native_receipts.py`

Provenance : produit. Empreinte : `f925e081d9538a4c3039e826aaf311b86e5a721a38320185e09d6aac76d1f259`.

Imports locaux : [src/harness/product/native_events.py](#script-8f024e4b3d3d5438).

Appels via imports résolus : [src/harness/product/native_events.py](#script-8f024e4b3d3d5438).

<a id="script-cd66a13b9041d404"></a>
### `src/harness/product/native_selection.py`

Provenance : produit. Empreinte : `036b6ebc00bed39860f6c8cb85c41b480dbd2dce728e211032b1c3e87782b9f6`.

Imports locaux : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

Appels via imports résolus : [src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b).

<a id="script-077c9f03af137759"></a>
### `src/harness/product/native_versions.py`

Provenance : produit. Empreinte : `491c0adbb979c87a567ab50f2f4672e4f389e412662edf8f4a35ebba9b7fee30`.

Imports locaux : —.

<a id="script-cb0a1f670d11f74f"></a>
### `src/harness/product/object_reference_routes.py`

Provenance : produit. Empreinte : `abd71354869a11c4e9c88b7e6d7aa7339578bc68db4f34fff40074c471813e16`.

Imports locaux : [src/harness/product/object_references.py](#script-856d89c3a78ec95b).

Appels via imports résolus : [src/harness/product/object_references.py](#script-856d89c3a78ec95b).

<a id="script-856d89c3a78ec95b"></a>
### `src/harness/product/object_references.py`

Provenance : produit. Empreinte : `03a4f9ac17549d13267b4cbf15ab305216e19fd5d22b069951b226112876ed62`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-baa2d300fef16b98"></a>
### `src/harness/product/pdf/__init__.py`

Provenance : produit. Empreinte : `64c3028b91f52834ce7f5597c4dee0e7e3f98114bf5c86b806a4edffcbad57f1`.

Imports locaux : [src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 59).

<a id="script-9bd9ee32d83e339d"></a>
### `src/harness/product/pdf/__main__.py`

Provenance : produit. Empreinte : `69048aabf0d7d5e649701d1048ea51844e7aa8742a29610de602f9c187dca358`.

Imports locaux : [src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/pdf/layout.py](#script-bfd51a9e2acca9f7).

Appels via imports résolus : [src/harness/product/pdf/layout.py](#script-bfd51a9e2acca9f7).

<a id="script-bfd51a9e2acca9f7"></a>
### `src/harness/product/pdf/layout.py`

Provenance : produit. Empreinte : `9ad6b736920f5fdea26ab975252048584e67dcbc3c25519dda0ea7358009b228`.

Imports locaux : [src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/pdf/mermaid.py](#script-6da50738a96185ed)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/reporting/cover.py](#script-485b0dbb7d3fa085)<br>[src/harness/reporting/pdf_style.py](#script-c41388c23d97c5e0)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

Appels via imports résolus : [src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/pdf/mermaid.py](#script-6da50738a96185ed)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/reporting/cover.py](#script-485b0dbb7d3fa085)<br>[src/harness/reporting/pdf_style.py](#script-c41388c23d97c5e0)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

<a id="script-6da50738a96185ed"></a>
### `src/harness/product/pdf/mermaid.py`

Provenance : produit. Empreinte : `12e7d53937ec5be6e642ff6e17d1ee968d131956cd410882be4f7aa9a4bf322f`.

Imports locaux : [src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98).

Appels via imports résolus : [src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98).

<a id="script-e7730dc912015398"></a>
### `src/harness/product/permissions.py`

Provenance : produit. Empreinte : `1fc3388960d156b400819ec1911455762578a6e536577432f929e525d3e96375`.

Imports locaux : —.

<a id="script-fd2f6cd94ea0cb6e"></a>
### `src/harness/product/presentation_history.py`

Provenance : produit. Empreinte : `26c7f00be47183b30e916f7bc0e21a49481efe82a5db9b37483e9652e2bba711`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/tool_labels.py](#script-6e8f0ec586821594)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/tool_labels.py](#script-6e8f0ec586821594)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-5dabef4ea326a4b7"></a>
### `src/harness/product/projection.py`

Provenance : produit. Empreinte : `c2914e4b29fe654bbb5978170f31c9445aef3bd2df02132f696b300ef8cd0964`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/tool_labels.py](#script-6e8f0ec586821594).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/tool_labels.py](#script-6e8f0ec586821594).

<a id="script-6a6cca087d0d7b78"></a>
### `src/harness/product/projection_delivery.py`

Provenance : produit. Empreinte : `2f21a8b2a6f9d06135662df319dc1e5ca9931338c564934f6ba283e4d0266083`.

Imports locaux : [src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-d99d7821059d7566"></a>
### `src/harness/product/provider_registry.py`

Provenance : produit. Empreinte : `7ddeac6918595ff22f333ea4db51c2f2869edb11d815909d28c1c9021d68d1d2`.

Imports locaux : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/core/store.py](#script-f52e82af0769c9c2)<br>[src/harness/persistence/connection.py](#script-5d59b68625cec3e2)<br>[src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-58b22a12064f728a"></a>
### `src/harness/product/provider_routes.py`

Provenance : produit. Empreinte : `9a02fdff227cd28ec33cd9b4f8ef4e29b81cdee645deccddcbf4980c17c890c4`.

Imports locaux : [src/harness/product/models.py](#script-842373ac3a36986c)<br>[src/harness/product/native_auth_jobs.py](#script-5c3b0eb909e49b52)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

Appels via imports résolus : [src/harness/product/native_auth_jobs.py](#script-5c3b0eb909e49b52)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

<a id="script-86997b5848f54b19"></a>
### `src/harness/product/providers.py`

Provenance : produit. Empreinte : `81cf6b5f705ef6ab2b154d368861f8559d0c082cfa8b6ddc4710a147eb4a5004`.

Imports locaux : [src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/api_engine.py](#script-a2f2bd2574531207)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_auth.py](#script-1dc6cd21f3e32211)<br>[src/harness/product/native_claude.py](#script-7323879ea44bec31)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_hooks.py](#script-4f1782a97a7ea5ce)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/product/api_connections.py](#script-0c0ff31f8de1580d)<br>[src/harness/product/api_engine.py](#script-a2f2bd2574531207)<br>[src/harness/product/frontend_catalog.py](#script-5d2433177485c722)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/native_auth.py](#script-1dc6cd21f3e32211)<br>[src/harness/product/native_claude.py](#script-7323879ea44bec31)<br>[src/harness/product/native_codex.py](#script-4a105c5440396efb)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/native_process.py](#script-b7b50c97d0fa319a)<br>[src/harness/product/native_versions.py](#script-077c9f03af137759)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-7071d346c5b78212"></a>
### `src/harness/product/read_evaluation.py`

Provenance : produit. Empreinte : `f4736405b1c9544aef533779411c03970177baa602dddf04e8387888f57f45e6`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

<a id="script-a660efe7fd06ba6e"></a>
### `src/harness/product/relational_opportunities.py`

Provenance : produit. Empreinte : `0972ecbad849aa399c4cf811976f1686f9e1fa0d1e96e0bbaeb5103654da715b`.

Imports locaux : [src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

Appels via imports résolus : [src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6).

<a id="script-09cba43e76791fbf"></a>
### `src/harness/product/runtime_bridge.py`

Provenance : produit. Empreinte : `6b54402172bd3b176a3dced6bfcd00ef3f2a847f758cd7417d639c0b928fed93`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/contracts.py](#script-f50c7a8587ab03bf)<br>[src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/inspection.py](#script-3a6cefce278d2b5b)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/capability_pipeline.py](#script-56ed9c11506fe520)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/methodology_catalog_authority.py](#script-592b367773a843bd)<br>[src/harness/product/methodology_reuse.py](#script-48f64e9dadafefb5)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/source_identity.py](#script-081ac827aa2d5890)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/product/usage_capabilities.py](#script-9aaf0f38c6db1131)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/context/contracts.py](#script-f50c7a8587ab03bf)<br>[src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/inspection.py](#script-3a6cefce278d2b5b)<br>[src/harness/product/access_evaluation.py](#script-3ca750e469fbf007)<br>[src/harness/product/capability_pipeline.py](#script-56ed9c11506fe520)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/file_scope.py](#script-936e1be1d107fdd3)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/product/knowledge_delivery.py](#script-06b0b9555f6bf92b)<br>[src/harness/product/lifecycle.py](#script-726cfc275b9cd924)<br>[src/harness/product/methodology_catalog_authority.py](#script-592b367773a843bd)<br>[src/harness/product/native_receipts.py](#script-acd59be92196c2c1)<br>[src/harness/product/projection.py](#script-5dabef4ea326a4b7)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/source_identity.py](#script-081ac827aa2d5890)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/product/usage_capabilities.py](#script-9aaf0f38c6db1131)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-ddfb60c651bf6f64"></a>
### `src/harness/product/server.py`

Provenance : produit. Empreinte : `35114e3fb305542981e50a859426b14cbdb0a0826aa69aff1e3ff7493e62fa76`.

Imports locaux : —.

<a id="script-081ac827aa2d5890"></a>
### `src/harness/product/source_identity.py`

Provenance : produit. Empreinte : `bcdb7b08ad2bf1402de5ff6685ce48856e506d842a2b4a2cad2ce3e1508bd82c`.

Imports locaux : [src/harness/connectors/identity.py](#script-68674019911140e4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/connectors/identity.py](#script-68674019911140e4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-dac61d92d95d49a2"></a>
### `src/harness/product/sql_policies.py`

Provenance : produit. Empreinte : `d8b0fc4b5d3e33e0cd0524c29688a800ca4876bfb3e9ea7b80cfe434c1fdb90a`.

Imports locaux : [src/harness/persistence/alembic/policies_0002.py](#script-6beb106908be1b97).

<a id="script-c6eb0026486fb808"></a>
### `src/harness/product/sql_scope.py`

Provenance : produit. Empreinte : `2c5d56fac22ab9ee901bae24b68a2f84c2a0cc1fcadc2011b3aedfd772fe40c1`.

Imports locaux : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-f16c3bfaf11e8a77"></a>
### `src/harness/product/store.py`

Provenance : produit. Empreinte : `175cb0fb98e2b4505105fe5fcd39eb28780443305d073c4317ff9ab7eabbe791`.

Imports locaux : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/artifacts.py](#script-81826f6dffc94de2)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/collaboration.py](#script-5c3f1f6d69b28f31)<br>[src/harness/product/conversation_titles.py](#script-499fe308e60d1535)<br>[src/harness/product/event_repository.py](#script-eddedd3286178620)<br>[src/harness/product/frontend_state.py](#script-b8bbb16508c5cbe4)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/provider_registry.py](#script-d99d7821059d7566)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/conversation_titles.py](#script-499fe308e60d1535)<br>[src/harness/product/event_repository.py](#script-eddedd3286178620)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/native_login_dispatch.py](#script-95ce4cc7a2fd53e3)<br>[src/harness/product/projection_delivery.py](#script-6a6cca087d0d7b78)<br>[src/harness/product/read_evaluation.py](#script-7071d346c5b78212)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-cec4cece999125dd"></a>
### `src/harness/product/task_leases.py`

Provenance : produit. Empreinte : `e7109f770906cc71eb8a62455db623bfa61b5e2ef5a7a397a1f93265245afeb4`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/dispatch_repository.py](#script-27fbc3660fa7205e)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/dispatch_repository.py](#script-27fbc3660fa7205e)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-f1c35b3e883587ac"></a>
### `src/harness/product/temporal_entailment.py`

Provenance : produit. Empreinte : `b3332e1ceaa9367d776ca15f90d4151a63a62b88f076bfb405bed0f477e09b58`.

Imports locaux : —.

<a id="script-6e8f0ec586821594"></a>
### `src/harness/product/tool_labels.py`

Provenance : produit. Empreinte : `48ce8bd26f0d85f6c75062e67711d124fd61f75dc036cb5bcee426c387b470ab`.

Imports locaux : —.

<a id="script-e59ad639cd1b17fa"></a>
### `src/harness/product/tool_methodology.py`

Provenance : produit. Empreinte : `770e39e295f88f9e6db85d4179e6385e01f27ec8c5b6cfade33e9a11fd2eec3f`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/retention.py](#script-1311229f47970172)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_limits.py](#script-b94b76a473012039)<br>[src/harness/product/methodology_observations.py](#script-637af7d0472ca864)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/observations.py](#script-95bcf21afa7517bd)<br>[src/harness/data/catalog_freshness.py](#script-36342339adb4e1ea)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/knowledge/assistance.py](#script-d7426abb0182975f)<br>[src/harness/knowledge/retention.py](#script-1311229f47970172)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_annotations.py](#script-315172cf8a54fa0b)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_limits.py](#script-b94b76a473012039)<br>[src/harness/product/methodology_observations.py](#script-637af7d0472ca864)<br>[src/harness/product/methodology_sql.py](#script-b2079d4096c0d6b0)<br>[src/harness/product/sql_scope.py](#script-c6eb0026486fb808)<br>[src/harness/relations/analytical_use.py](#script-4aff71e50a41f19b).

<a id="script-06f08974d853d339"></a>
### `src/harness/product/transactions.py`

Provenance : produit. Empreinte : `e1c5fc22b115683dd622b51066327fcb22632570228189b987f2313813ab21dd`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd).

<a id="script-de6447f4183da31a"></a>
### `src/harness/product/turn_authority.py`

Provenance : produit. Empreinte : `1c41df8d4b43e9d7f16a857f0426672e4595994cf22c29a31e458003f9967325`.

Imports locaux : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-6ef65e820f981fd6"></a>
### `src/harness/product/turn_execution.py`

Provenance : produit. Empreinte : `00c72b8f89ee57ff23a4bdae57e3f3c8bead5ec4248aba495f51039fe71cdebf`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea)<br>[src/harness/product/answer_publication.py](#script-1183a4cb9b0d08bc)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/background_jobs.py](#script-a90fefebe4a958fe)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/context_recovery.py](#script-d06ed7993cc4da55)<br>[src/harness/product/documents.py](#script-02dc6bdb61026bf5)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_execution.py](#script-c2cfc2eadb4fb243)<br>[src/harness/product/knowledge_authority.py](#script-ffd4eb374076f44e)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_review.py](#script-94bc7d0af42875ee)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a)<br>[src/harness/product/verification_contract.py](#script-ea0c3532e24c1ed5)<br>[src/harness/product/welcome.py](#script-797ab2d6133ece5f).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/answer_publication.py](#script-1183a4cb9b0d08bc)<br>[src/harness/product/context_history.py](#script-f5ae7a91168391af)<br>[src/harness/product/context_recovery.py](#script-d06ed7993cc4da55)<br>[src/harness/product/execution_errors.py](#script-63719220e7af2f5e)<br>[src/harness/product/file_subjects.py](#script-2e8207e8a309a458)<br>[src/harness/product/investigation_execution.py](#script-c2cfc2eadb4fb243)<br>[src/harness/product/methodology_continuation.py](#script-a634faa857b98dea)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/methodology_review.py](#script-94bc7d0af42875ee)<br>[src/harness/product/native_policy.py](#script-9c9b7dfd6023b51b)<br>[src/harness/product/presentation_history.py](#script-fd2f6cd94ea0cb6e)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/task_leases.py](#script-cec4cece999125dd)<br>[src/harness/product/turn_authority.py](#script-de6447f4183da31a).

<a id="script-9aaf0f38c6db1131"></a>
### `src/harness/product/usage_capabilities.py`

Provenance : produit. Empreinte : `87e63d3e9e883534cba5b65d7d540ba80dd29038dd0388e66f436c9b9dfcf23b`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/results/product_usage.py](#script-5caa1f8461efcdcd).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product/frontend_usage.py](#script-7e3a316b287824bb)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/results/product_usage.py](#script-5caa1f8461efcdcd).

<a id="script-03c9467168e6dd0d"></a>
### `src/harness/product/verification.py`

Provenance : produit. Empreinte : `c66d58afd0d93b8ffad05db3d7ec3de6fcea321651b3a5eaae26e5fcaadfba92`.

Imports locaux : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

Appels via imports résolus : [src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/transactions.py](#script-06f08974d853d339).

<a id="script-ea0c3532e24c1ed5"></a>
### `src/harness/product/verification_contract.py`

Provenance : produit. Empreinte : `afcb8a73d7b125144c39bb8b025dd31fd23eb651dd83550d854d3bce24db2a23`.

Imports locaux : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/knowledge/cardinality.py](#script-22c2808d157185ff)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/compat/semantics.py](#script-c1f128d8cd62465c)<br>[src/harness/knowledge/cardinality.py](#script-22c2808d157185ff)<br>[src/harness/product/analytical_contract.py](#script-dd9a3554840397c7)<br>[src/harness/product/methodology_intent.py](#script-9c5db529d60e7da6)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-797ab2d6133ece5f"></a>
### `src/harness/product/welcome.py`

Provenance : produit. Empreinte : `93c006413930a847538254610588d6f882db27b19a6ad5ab859ed477eee45b66`.

Imports locaux : [src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

Appels via imports résolus : [src/harness/clients/hooks.py](#script-873385d7ad3ba50b)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77).

<a id="script-326cd61a17b58a81"></a>
### `src/harness/product/workspace_resolution.py`

Provenance : produit. Empreinte : `02630f059f0d5d6fa02c1f86fac411d441d249ed2da56063eeeae7bb48b1d1f8`.

Imports locaux : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea).

Appels via imports résolus : [src/harness/persistence/security.py](#script-9a35db558bc3b1b4)<br>[src/harness/product/admin_service.py](#script-252f7437ea701eea).

## src/harness/product_admin.py

<a id="script-17e7bfa08999d30d"></a>
### `src/harness/product_admin.py`

Provenance : produit. Empreinte : `63acd82f1d6e2a35535b0085c36e5b23431d92b140d48a1a042cac13b398c9d4`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/core/authorization.py](#script-626f1139848f6e79)<br>[src/harness/data/orchestration.py](#script-c1f2f91f0f59a1ff)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product/workspace_resolution.py](#script-326cd61a17b58a81)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

## src/harness/product_cli.py

<a id="script-d674a249c352c68f"></a>
### `src/harness/product_cli.py`

Provenance : produit. Empreinte : `58d48b392c3bdbe7fb5d441dfdc913a1b5dae2a969f017aa94adc2f48790facc`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/migrations.py](#script-50694997e40c1ec0)<br>[src/harness/product/app.py](#script-be92ec2907d59a9c)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/connector_templates.py](#script-07c3338c65540e10)<br>[src/harness/product/gateway.py](#script-c9c16eaf918ab289)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456)<br>[src/harness/product/knowledge_operator.py](#script-bd88c29368e1186b)<br>[src/harness/product/knowledge_repair.py](#script-d9d19e38450bff79)<br>[src/harness/product/knowledge_reset.py](#script-ae8e530e14f5a97c)<br>[src/harness/product/knowledge_reset_recovery.py](#script-90b37d81ae863538)<br>[src/harness/product/native_profile_cli.py](#script-32ae770803ccf11b)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_admin.py](#script-17e7bfa08999d30d)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/backup.py](#script-3dc10106491317a7)<br>[src/harness/persistence/migrations.py](#script-50694997e40c1ec0)<br>[src/harness/product/app.py](#script-be92ec2907d59a9c)<br>[src/harness/product/auth.py](#script-c269b32e648d56da)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/connector_templates.py](#script-07c3338c65540e10)<br>[src/harness/product/gateway.py](#script-c9c16eaf918ab289)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456)<br>[src/harness/product/knowledge_operator.py](#script-bd88c29368e1186b)<br>[src/harness/product/knowledge_repair.py](#script-d9d19e38450bff79)<br>[src/harness/product/knowledge_reset.py](#script-ae8e530e14f5a97c)<br>[src/harness/product/knowledge_reset_recovery.py](#script-90b37d81ae863538)<br>[src/harness/product/native_profile_cli.py](#script-32ae770803ccf11b)<br>[src/harness/product/providers.py](#script-86997b5848f54b19)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/server.py](#script-ddfb60c651bf6f64)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_admin.py](#script-17e7bfa08999d30d)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

## src/harness/product_release.py

<a id="script-e2e0fc53c6754940"></a>
### `src/harness/product_release.py`

Provenance : produit. Empreinte : `4a364462a6e46f2f996e67b68e147be88a622c913957baa3fe31baa4fa553be1`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/persistence/revisions.py](#script-8d9f7cb52037fe41)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 147), `subprocess.run` (ligne 154).

## src/harness/quality_monitoring.py

<a id="script-aa7b1d938c4e5d77"></a>
### `src/harness/quality_monitoring.py`

Provenance : produit. Empreinte : `212187d7288d60a53ab4c2b810b62feab6c5c8ff515f1469249c9d6ee69ef3dd`.

Imports locaux : —.

## src/harness/relations

<a id="script-c0df08460dc5e18f"></a>
### `src/harness/relations/__init__.py`

Provenance : produit. Empreinte : `1c7de7151320436b6041ed2ab4af0725e141258e444dc698729c54e81600d929`.

Imports locaux : [src/harness/relations/compiler.py](#script-27a4c1f577a8674c)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0)<br>[src/harness/relations/schema.py](#script-9bf92c81c1ac749e)<br>[src/harness/relations/store.py](#script-51b848f5fe2aae35)<br>[src/harness/relations/validation.py](#script-1081cb457eaa41de).

<a id="script-4aff71e50a41f19b"></a>
### `src/harness/relations/analytical_use.py`

Provenance : produit. Empreinte : `acbc41edd5f3521685f7744398845f03e2a14737dc174e7c184901c8946c1f95`.

Imports locaux : —.

<a id="script-27a4c1f577a8674c"></a>
### `src/harness/relations/compiler.py`

Provenance : produit. Empreinte : `5951c6446862f8480224024ee13bfeb754701c4f4dfc2112f157044cf4168450`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-6562d92ba4b82afa"></a>
### `src/harness/relations/methodology.py`

Provenance : produit. Empreinte : `e8fabb116edc4d8cdf56fb6d458f530cb2a963b14fe6cd720c4210e099058e47`.

Imports locaux : —.

<a id="script-58eb82b50e434cf0"></a>
### `src/harness/relations/models.py`

Provenance : produit. Empreinte : `f26e57474eabb72a38be1bc2798a85d2109bbe415f8a3b42599a910b89b35825`.

Imports locaux : [src/harness/data/sources.py](#script-a2f58e7b07668585).

Appels via imports résolus : [src/harness/data/sources.py](#script-a2f58e7b07668585).

<a id="script-3bfb984794f258e5"></a>
### `src/harness/relations/observations.py`

Provenance : produit. Empreinte : `6a5b9cddbe97b028124aac7cdb59142bc20867d210f3e79d38bf90f9abdedd14`.

Imports locaux : [src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/connectors/relation_observations.py](#script-c9e1dd24f26cd70a)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

<a id="script-9bf92c81c1ac749e"></a>
### `src/harness/relations/schema.py`

Provenance : produit. Empreinte : `d670d1a724b45afc449e540b2f6562178ffd552ac048e86e1c9448a4e371195e`.

Imports locaux : [src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-51b848f5fe2aae35"></a>
### `src/harness/relations/store.py`

Provenance : produit. Empreinte : `ea0d13f4584eacb4dda86a8d82ab951101b9250ed8d068b6c71dfe0b806520b4`.

Imports locaux : [src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/relations/models.py](#script-58eb82b50e434cf0).

<a id="script-1081cb457eaa41de"></a>
### `src/harness/relations/validation.py`

Provenance : produit. Empreinte : `aea11fd5e63225d4d979f40871e83e8481a756f26be41835d550b01739ea54f7`.

Imports locaux : [src/harness/relations/compiler.py](#script-27a4c1f577a8674c)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

Appels via imports résolus : [src/harness/relations/compiler.py](#script-27a4c1f577a8674c)<br>[src/harness/relations/models.py](#script-58eb82b50e434cf0).

## src/harness/reporting

<a id="script-541155d5bd632e07"></a>
### `src/harness/reporting/__init__.py`

Provenance : produit. Empreinte : `0b3342f4d64643e329b5ac8f85f88709f764d0ac9902e1913e752b8c517c59ae`.

Imports locaux : —.

<a id="script-485b0dbb7d3fa085"></a>
### `src/harness/reporting/cover.py`

Provenance : produit. Empreinte : `bccb7e377664db1467e494f52f6834f578051ca7d6ffba3da6fe6e92abe9eb7d`.

Imports locaux : [src/harness/reporting/pdf_style.py](#script-c41388c23d97c5e0)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

Appels via imports résolus : [src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

<a id="script-31e0e7d86c1eb534"></a>
### `src/harness/reporting/documentation.py`

Provenance : produit. Empreinte : `3860a853cfa3a743a31118c0afda7ce7118098c9bc14b6f59b0a7da2c0575c55`.

Imports locaux : [src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/reporting/source_facts.py](#script-70d72f6f3b821b55).

Appels via imports résolus : [src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/reporting/source_facts.py](#script-70d72f6f3b821b55).

<a id="script-f9d1a7a0940a2f9e"></a>
### `src/harness/reporting/pdf_cli.py`

Provenance : produit. Empreinte : `ebfb44ccd45596f926848eb00b667529245abf8f4a5b6b33215e97bedadff7f5`.

Imports locaux : [src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/pdf/layout.py](#script-bfd51a9e2acca9f7)<br>[src/harness/reporting/style.py](#script-33bd6f66bf944f8a).

Appels via imports résolus : [src/harness/files/paths.py](#script-9b19cb3d45afa6b9)<br>[src/harness/product/pdf/__init__.py](#script-baa2d300fef16b98)<br>[src/harness/product/pdf/layout.py](#script-bfd51a9e2acca9f7).

<a id="script-c41388c23d97c5e0"></a>
### `src/harness/reporting/pdf_style.py`

Provenance : produit. Empreinte : `6e22a280fae52897cbdf486e7c9da87b96045cefdc40f4a17e2f54d15159bae8`.

Imports locaux : —.

<a id="script-70d72f6f3b821b55"></a>
### `src/harness/reporting/source_facts.py`

Provenance : produit. Empreinte : `818215793ac2eb96065b7db885dfcbed0948ee902cdaccfd9c188e7c03cb678e`.

Imports locaux : [src/harness/compat/descriptions.py](#script-6fa74937eb338cc0).

<a id="script-33bd6f66bf944f8a"></a>
### `src/harness/reporting/style.py`

Provenance : produit. Empreinte : `2c65ee4bcbf547621248f4096fe22ce352fe35aa0d805f58af0b3c18d0f84908`.

Imports locaux : —.

## src/harness/results

<a id="script-ee3faa34c3a46f56"></a>
### `src/harness/results/__init__.py`

Provenance : produit. Empreinte : `d48b12e3525ef07f9efac5ed31b360297e6f12b0c4cf70c5a034626686ede585`.

Imports locaux : [src/harness/results/contracts.py](#script-5886c70c5849a930).

<a id="script-0d0ea6684132fc24"></a>
### `src/harness/results/canonical_contracts.py`

Provenance : produit. Empreinte : `7d3ec2021085930652f9c9486f1990d37a39043db0a36bdb01de01d061fdafd0`.

Imports locaux : [src/harness/relations/__init__.py](#script-c0df08460dc5e18f)<br>[src/harness/results/contracts.py](#script-5886c70c5849a930).

Appels via imports résolus : [src/harness/results/contracts.py](#script-5886c70c5849a930).

<a id="script-d7ce81ecba4d250e"></a>
### `src/harness/results/capture.py`

Provenance : produit. Empreinte : `cf91b76637b021a653381c3dd94cd533af34a027cf09f5d7fb18883d144c5185`.

Imports locaux : [src/harness/results/values.py](#script-3efd5c5b87b3cb80).

Appels via imports résolus : [src/harness/results/values.py](#script-3efd5c5b87b3cb80).

<a id="script-5886c70c5849a930"></a>
### `src/harness/results/contracts.py`

Provenance : produit. Empreinte : `e6e9744247f67127f6d96a7effdf0ec50851db9e70e58920ad637075e8ec8b75`.

Imports locaux : [src/harness/compat/canonical.py](#script-d08700908644e679)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/results/canonical_contracts.py](#script-0d0ea6684132fc24).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/results/canonical_contracts.py](#script-0d0ea6684132fc24).

<a id="script-3a480aca34078a65"></a>
### `src/harness/results/file_relations.py`

Provenance : produit. Empreinte : `e0af69bb6470b1b302ee3481bcbf96fae50253a9174ad69844edf472c5098b03`.

Imports locaux : —.

<a id="script-5caa1f8461efcdcd"></a>
### `src/harness/results/product_usage.py`

Provenance : produit. Empreinte : `77865d0b34b9b42c316a9d859f8173eced9104a0da1cdb950126ed47c1d8db9b`.

Imports locaux : [src/harness/results/contracts.py](#script-5886c70c5849a930).

Appels via imports résolus : [src/harness/results/contracts.py](#script-5886c70c5849a930).

<a id="script-9a1889c7e66c44ab"></a>
### `src/harness/results/query_errors.py`

Provenance : produit. Empreinte : `7a3d46edc9863d2243459b4921f6f7245e8f37fb69e57145b4c37e2dac9ca8a4`.

Imports locaux : —.

<a id="script-3efd5c5b87b3cb80"></a>
### `src/harness/results/values.py`

Provenance : produit. Empreinte : `f8f1a4e11f3161134bee99cae90acf0ec1b77be76bbcf44080c8a142bf109db8`.

Imports locaux : —.

## src/harness/spreadsheets

<a id="script-7fc5a7ccd19d8510"></a>
### `src/harness/spreadsheets/__init__.py`

Provenance : produit. Empreinte : `9c73a051ff33aafff54e0d56754925631c96960a9b6379f22665220c2a467fbb`.

Imports locaux : [src/harness/files/errors.py](#script-53681b4cb9310eb3)<br>[src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8)<br>[src/harness/spreadsheets/contracts.py](#script-b030ec5ff1edd793)<br>[src/harness/spreadsheets/provenance.py](#script-7dff66a8fdb77961)<br>[src/harness/spreadsheets/tabular.py](#script-8723c4a07f6fc6cc)<br>[src/harness/spreadsheets/workbook.py](#script-461c89ceb8a988f9).

Appels via imports résolus : [src/harness/files/tabular.py](#script-896097b16ce0e019)<br>[src/harness/files/workbook_style.py](#script-34947fd73708b2d8)<br>[src/harness/spreadsheets/contracts.py](#script-b030ec5ff1edd793)<br>[src/harness/spreadsheets/provenance.py](#script-7dff66a8fdb77961)<br>[src/harness/spreadsheets/tabular.py](#script-8723c4a07f6fc6cc)<br>[src/harness/spreadsheets/workbook.py](#script-461c89ceb8a988f9).

<a id="script-b030ec5ff1edd793"></a>
### `src/harness/spreadsheets/contracts.py`

Provenance : produit. Empreinte : `fa19d5c2d97f884b7f04ae714736f8a8e8eaa87c23fa266124a1c5e766f79fc9`.

Imports locaux : —.

<a id="script-1c0634c1136c1f30"></a>
### `src/harness/spreadsheets/joins.py`

Provenance : produit. Empreinte : `c93f970edb4d30a83f08054eb5a10278b90157f6a3a4ef8e83ff4fe63a3970e5`.

Imports locaux : [src/harness/results/file_relations.py](#script-3a480aca34078a65).

<a id="script-e7bd19eb37c6e6d9"></a>
### `src/harness/spreadsheets/planner.py`

Provenance : produit. Empreinte : `269dd458a665662c66d743a11359c2529629a37e76272b8e32c7572213229dba`.

Imports locaux : [src/harness/spreadsheets/contracts.py](#script-b030ec5ff1edd793).

<a id="script-8f690b8e5e8e1ffd"></a>
### `src/harness/spreadsheets/profiling.py`

Provenance : produit. Empreinte : `00fc98ce574be36ae8cb143a7914bbaa964ebf04cf14d769e28c387306f6d0a1`.

Imports locaux : —.

<a id="script-7dff66a8fdb77961"></a>
### `src/harness/spreadsheets/provenance.py`

Provenance : produit. Empreinte : `c24c193fc44b152e491fb15d676ee4e9352569f2dab10a08017c2010589574ff`.

Imports locaux : —.

<a id="script-8723c4a07f6fc6cc"></a>
### `src/harness/spreadsheets/tabular.py`

Provenance : produit. Empreinte : `7ba35319d43cd3c6095d482dbabb3685ddf3611a06aeb3432eb391d451730268`.

Imports locaux : [src/harness/spreadsheets/provenance.py](#script-7dff66a8fdb77961).

Appels via imports résolus : [src/harness/spreadsheets/provenance.py](#script-7dff66a8fdb77961).

<a id="script-461c89ceb8a988f9"></a>
### `src/harness/spreadsheets/workbook.py`

Provenance : produit. Empreinte : `370352956d2402b62c5c544a6f53a52aa475a9e31c98dd12859535f75acb174d`.

Imports locaux : [src/harness/spreadsheets/contracts.py](#script-b030ec5ff1edd793)<br>[src/harness/spreadsheets/planner.py](#script-e7bd19eb37c6e6d9)<br>[src/harness/spreadsheets/profiling.py](#script-8f690b8e5e8e1ffd)<br>[src/harness/spreadsheets/tabular.py](#script-8723c4a07f6fc6cc).

Appels via imports résolus : [src/harness/spreadsheets/planner.py](#script-e7bd19eb37c6e6d9)<br>[src/harness/spreadsheets/profiling.py](#script-8f690b8e5e8e1ffd)<br>[src/harness/spreadsheets/tabular.py](#script-8723c4a07f6fc6cc).

## src/harness/sql_policy.py

<a id="script-d09f31599897adca"></a>
### `src/harness/sql_policy.py`

Provenance : produit. Empreinte : `9b9199b17fcb418af3f54802e50fbbd7e8b4ef4635f1b734e586e3e7c93baeb4`.

Imports locaux : —.

## src/harness/telemetry

<a id="script-c80ad123f3b7772d"></a>
### `src/harness/telemetry/__init__.py`

Provenance : produit. Empreinte : `cccb5414941eab604dffd1c856d34327ff2f9f9d0f46d101eb54056055bbdd0f`.

Imports locaux : —.

<a id="script-38a600f458ad831a"></a>
### `src/harness/telemetry/assets/fleet_dashboard.js`

Provenance : produit. Empreinte : `750f875887ed3083b70d797395495a0b4c00cfd48e1fdc5675ae50a33ae06add`.

Imports locaux : —.

<a id="script-2875135441fbdc68"></a>
### `src/harness/telemetry/codeburn_bridge.py`

Provenance : produit. Empreinte : `8eabe1abe6511d54a77d6b80b9ee9d34fea0695e8aad605d73fdec15d0139ef1`.

Imports locaux : [src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/usage_tracker.py](#script-5101927c1e222b3b).

Appels via imports résolus : [src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/usage_tracker.py](#script-5101927c1e222b3b).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 90), `subprocess.run` (ligne 119).

<a id="script-bfc11a7bf6689e9f"></a>
### `src/harness/telemetry/context.py`

Provenance : produit. Empreinte : `e0dc8002dcdf17a3b843ca0a1dbca7b904f62e5f84466617ec75e75edcbf957f`.

Imports locaux : [src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

Appels via imports résolus : [src/harness/knowledge/context.py](#script-e2296b9c960c3f8e).

<a id="script-466a29c1adf10581"></a>
### `src/harness/telemetry/cost_registry.py`

Provenance : produit. Empreinte : `244d8cd1f228c4f0d5f4594d4bc9ad11e85966fc2ac012057a88aae230175df3`.

Imports locaux : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

<a id="script-48120f21fc0c9c18"></a>
### `src/harness/telemetry/demonstrability_score.py`

Provenance : produit. Empreinte : `ea67fc37388801bf7f98a602cca39bd05976a6cc28d9bd38ae5c4f88f6640079`.

Imports locaux : [src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

Appels via imports résolus : [src/harness/analysis/quality.py](#script-53023a34070c7271)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

<a id="script-1fb002fa24370ebd"></a>
### `src/harness/telemetry/evidence_ledger.py`

Provenance : produit. Empreinte : `cb5371cb9bd6a64afcb9dd35ebf90de6da8f8bfdfaef872ea5f635ded109fd2c`.

Imports locaux : [src/harness/analysis/measure.py](#script-b56a84fe8d401cc2)<br>[src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

Appels via imports résolus : [src/harness/persistence/__init__.py](#script-9d67297dea3a47cd)<br>[src/harness/persistence/retry.py](#script-5ab272ae9996c9d6)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f).

Frontières à résoudre à l’exécution : `__import__` (ligne 19).

<a id="script-6064c74dee901036"></a>
### `src/harness/telemetry/fleet_cost_report.py`

Provenance : produit. Empreinte : `02ba3b61e65e6bc568dbdc02541e280629ac4f1db74e12223b57b2f1e9a1306a`.

Imports locaux : [src/harness/reporting/pdf_cli.py](#script-f9d1a7a0940a2f9e)<br>[src/harness/telemetry/codeburn_bridge.py](#script-2875135441fbdc68)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/fleet_dashboard.py](#script-1511b77b137bd949)<br>[src/harness/telemetry/harness_usage.py](#script-77c8ccff65d7ced9)<br>[src/harness/telemetry/legends.py](#script-ffa85ac0cb6be956)<br>[src/harness/telemetry/usage_render.py](#script-ab4c1e410504f300).

Appels via imports résolus : [src/harness/reporting/pdf_cli.py](#script-f9d1a7a0940a2f9e)<br>[src/harness/telemetry/codeburn_bridge.py](#script-2875135441fbdc68)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/fleet_dashboard.py](#script-1511b77b137bd949)<br>[src/harness/telemetry/harness_usage.py](#script-77c8ccff65d7ced9)<br>[src/harness/telemetry/legends.py](#script-ffa85ac0cb6be956)<br>[src/harness/telemetry/usage_render.py](#script-ab4c1e410504f300).

<a id="script-1511b77b137bd949"></a>
### `src/harness/telemetry/fleet_dashboard.py`

Provenance : produit. Empreinte : `b513235d0ce44bc1b9e4acc7a5a0e9e313d220855420958e060b266692ed831f`.

Imports locaux : [src/harness/telemetry/fleet_cost_report.py](#script-6064c74dee901036)<br>[src/harness/telemetry/legends.py](#script-ffa85ac0cb6be956).

Appels via imports résolus : [src/harness/telemetry/fleet_cost_report.py](#script-6064c74dee901036)<br>[src/harness/telemetry/legends.py](#script-ffa85ac0cb6be956).

<a id="script-77c8ccff65d7ced9"></a>
### `src/harness/telemetry/harness_usage.py`

Provenance : produit. Empreinte : `5dbf25d1d16732039bba41b44935a9fcc8f328c05b6634848b0a09acc9ac4ff8`.

Imports locaux : —.

<a id="script-ffa85ac0cb6be956"></a>
### `src/harness/telemetry/legends.py`

Provenance : produit. Empreinte : `1dd91411f16206576e7ea4673419f6c5bcda30856ebd3c07db86d035f13b63e3`.

Imports locaux : —.

<a id="script-56f47e6c5ae13cb4"></a>
### `src/harness/telemetry/mcp_logger.py`

Provenance : produit. Empreinte : `ab71401794ff85d9f1aaee529d12fc44e6400c77de8964c9cd7373887a679272`.

Imports locaux : [src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

Appels via imports résolus : [src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/evidence_ledger.py](#script-1fb002fa24370ebd).

<a id="script-6defdc2f72632ece"></a>
### `src/harness/telemetry/mcp_perf.py`

Provenance : produit. Empreinte : `12f0a5bb3b54167700003483485fbd065f28ad4271082b0cf10cef408059a444`.

Imports locaux : [src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

Appels via imports résolus : [src/harness/telemetry/mcp_logger.py](#script-56f47e6c5ae13cb4).

<a id="script-35b4cba4d408e448"></a>
### `src/harness/telemetry/tools.py`

Provenance : produit. Empreinte : `ff0eb32271351ff858eb9d4fe0dc30095479e0e55cb49b7519c3c1e887f760e0`.

Imports locaux : [src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/codeburn_bridge.py](#script-2875135441fbdc68)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/usage_render.py](#script-ab4c1e410504f300)<br>[src/harness/telemetry/usage_tracker.py](#script-5101927c1e222b3b).

Appels via imports résolus : [src/harness/results/capture.py](#script-d7ce81ecba4d250e)<br>[src/harness/telemetry/codeburn_bridge.py](#script-2875135441fbdc68)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581)<br>[src/harness/telemetry/usage_render.py](#script-ab4c1e410504f300)<br>[src/harness/telemetry/usage_tracker.py](#script-5101927c1e222b3b).

<a id="script-ab4c1e410504f300"></a>
### `src/harness/telemetry/usage_render.py`

Provenance : produit. Empreinte : `0c6a4a8fbca611b85ef52589aaeb404b439f1576ca7a058fd76a00d932a4c963`.

Imports locaux : [src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581).

<a id="script-5101927c1e222b3b"></a>
### `src/harness/telemetry/usage_tracker.py`

Provenance : produit. Empreinte : `d5f9eb065487e74103e327db5b2219ee13f9bba25a5bba59217f5a3f6a8d37c3`.

Imports locaux : [src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581).

Appels via imports résolus : [src/harness/telemetry/context.py](#script-bfc11a7bf6689e9f)<br>[src/harness/telemetry/cost_registry.py](#script-466a29c1adf10581).

## src/harness/transports

<a id="script-e01eec1043534058"></a>
### `src/harness/transports/__init__.py`

Provenance : produit. Empreinte : `9c36fe97ef4ad1f561522f33afad5744bb9aadf07f761af7d082b2bf68858847`.

Imports locaux : —.

<a id="script-e09ccb5f31f83242"></a>
### `src/harness/transports/approval.py`

Provenance : produit. Empreinte : `046cd16447894324cb5968f31d4f4260127b810b7e6a3d27d217003def42c7b8`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/store.py](#script-f52e82af0769c9c2).

<a id="script-d86cfe1fd94f3926"></a>
### `src/harness/transports/controls.py`

Provenance : produit. Empreinte : `3edd1b47cd8024cb6a0f9b70461cdec7de14a615cca27faecbdd63b37547c5f2`.

Imports locaux : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/spreadsheets/__init__.py](#script-7fc5a7ccd19d8510)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-2ff62eaba8d95326"></a>
### `src/harness/transports/mcp.py`

Provenance : produit. Empreinte : `b75c435d5a02365dc41187da35da240d9f39c8f37d747226674f6889a4fc3c4b`.

Imports locaux : [src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/transports/approval.py](#script-e09ccb5f31f83242)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/context/results.py](#script-101a297ed96ddb62)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940)<br>[src/harness/results/__init__.py](#script-ee3faa34c3a46f56)<br>[src/harness/transports/approval.py](#script-e09ccb5f31f83242)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-a0b110bb5d79ae08"></a>
### `src/harness/transports/schema_compaction.py`

Provenance : produit. Empreinte : `7355a1a2eb67862791d6bff0f103597a4a001070e75fc4615440a9898635d656`.

Imports locaux : —.

<a id="script-697add53063956dd"></a>
### `src/harness/transports/tool_names.py`

Provenance : produit. Empreinte : `5f57058006c44b6385d911b62d04e5c224b27dcfd7c673fb4a5b8b94a86097f2`.

Imports locaux : [src/harness/core/registry.py](#script-a6659eccfcd8d186)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926).

Appels via imports résolus : [src/harness/core/registry.py](#script-a6659eccfcd8d186).

## tools

<a id="script-891826b271c3d3f1"></a>
### `tools/build_demo_release.py`

Provenance : opérateur. Empreinte : `2363c508f7861533e5944d1bc4a78117f9a3edc3233faabc1a6a55766b9c369e`.

Imports locaux : —.

<a id="script-9911ebe6b00be601"></a>
### `tools/build_product_release.py`

Provenance : opérateur. Empreinte : `9aa294444fb2a767659c3a84eaf368ff54bc8fcb67780010ad9515084a0059b1`.

Imports locaux : [src/harness/product/documentation.py](#script-53e3687d1b458828)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/product_release.py](#script-e2e0fc53c6754940).

<a id="script-f0b05e0216b471c1"></a>
### `tools/build_release.py`

Provenance : opérateur. Empreinte : `964d96da628e9944771a28460a5a3e0e26d9ee3b7bdfd9fd4c5afd76d0810ae4`.

Imports locaux : [src/harness/product/documentation.py](#script-53e3687d1b458828).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 69).

<a id="script-b4c5fa327a3f69e1"></a>
### `tools/cache_core_dependencies.py`

Provenance : opérateur. Empreinte : `fde678f8a946b385c8a6d91ec68390239d7f8fbdf2a0d30ff52c1901d1440ca7`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 35), `subprocess.run` (ligne 59).

<a id="script-c3f7090fe8202bba"></a>
### `tools/check_documentation.py`

Provenance : opérateur. Empreinte : `717cdf31e4684aa0c46b1e2a66f9b2f31cd7caf5da41417838b766c6183d1156`.

Imports locaux : [src/harness/product/documentation.py](#script-53e3687d1b458828).

<a id="script-46d68418ce44a0ee"></a>
### `tools/check_parity.py`

Provenance : opérateur. Empreinte : `7e8cd630c1ab6cdc4f6a6f8f491e1d5628c229e74f7aa2d13934b7385ca85564`.

Imports locaux : [src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[tools/compatibility_baseline.py](#script-3036847291c0052f).

Appels via imports résolus : [src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/compat/contracts.py](#script-50339c758d76838f)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[tools/compatibility_baseline.py](#script-3036847291c0052f).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 163).

<a id="script-ef04d8f39d40deb2"></a>
### `tools/check_source_readiness.py`

Provenance : opérateur. Empreinte : `216e161856419e7fc8054c489ae9cd1e7887940504ae6bb56692391bdb528366`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2).

<a id="script-7dd52bcf8a5e9b88"></a>
### `tools/check_welcome_transcript.py`

Provenance : opérateur. Empreinte : `da81898c0e7363f17cbac5751cc43dcbfdc59ef981ab1514c43103315017727f`.

Imports locaux : —.

<a id="script-3036847291c0052f"></a>
### `tools/compatibility_baseline.py`

Provenance : opérateur. Empreinte : `806b0a14a6b1fd621a11dea728986ed1356fad42cf929cdc17994df4e696e416`.

Imports locaux : —.

<a id="script-ec582a5e64e28c2f"></a>
### `tools/deployment_service.py`

Provenance : opérateur. Empreinte : `4c404d5672d5d4efdc65d413ba8c12c99f56c1a071f53ec03355dd903f7de898`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `os.execve` (ligne 45).

<a id="script-d1e59db2c4a21016"></a>
### `tools/desktop_preflight.py`

Provenance : opérateur. Empreinte : `f08ff810268ca3d9b09ef1784368631d46f227f4eda3485d33e997bd8f9debf0`.

Imports locaux : [src/harness/__init__.py](#script-a86bdfa0ae877eff)<br>[src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hook_receipts.py](#script-324120ccccc6d3ff)<br>[src/harness/clients/security.py](#script-51be9a37b7041988).

Appels via imports résolus : [src/harness/clients/export.py](#script-3d8abaf257d7c072)<br>[src/harness/clients/hook_receipts.py](#script-324120ccccc6d3ff)<br>[src/harness/clients/security.py](#script-51be9a37b7041988).

Frontières à résoudre à l’exécution : `subprocess.Popen` (ligne 40).

<a id="script-3cae588569f51d50"></a>
### `tools/documentation_inventory.py`

Provenance : opérateur. Empreinte : `ee0758807d11162d8967de1c6b4311097b3b90957bd697cfdf6f606bf88450b0`.

Imports locaux : —.

<a id="script-c99288510b8ff080"></a>
### `tools/installed_connector_recipe.py`

Provenance : opérateur. Empreinte : `f291309a5ef0659f6aa2e02b65954c8ddf08a3d9e5694d6d9bc217848bf7dd4c`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 74).

<a id="script-b52a02b9d844c5d4"></a>
### `tools/launch_codex_desktop.py`

Provenance : opérateur. Empreinte : `2b7923d55509d6ffe4e998c88ced9c7a8f7872ee6c9f9227cbcac9df90a48c69`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 117), `subprocess.Popen` (ligne 478), `__import__` (ligne 595).

<a id="script-32b4d912378a41be"></a>
### `tools/migration_inventory.py`

Provenance : opérateur. Empreinte : `bd1b1856f5d399f5a196a1b85e7e628b28c5d9beceb2c7d92b16da75d2bce820`.

Imports locaux : —.

<a id="script-21ec15e8712b07da"></a>
### `tools/permission_inventory.py`

Provenance : opérateur. Empreinte : `b4d29f97cbef6f46e5798217ed0d4968154d15d4d109c68f29f1b28903a4a687`.

Imports locaux : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/knowledge/__init__.py](#script-a4b81b2445ffc0c2)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/industrial_permissions.py](#script-06031e6a8bc844e3)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/app.py](#script-7a5267f3571fc562)<br>[src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/product/document_outputs.py](#script-a974f86fa337119a)<br>[src/harness/product/industrial_permissions.py](#script-06031e6a8bc844e3)<br>[src/harness/product/knowledge_capabilities.py](#script-a9e5751cfd300128)<br>[src/harness/transports/controls.py](#script-d86cfe1fd94f3926)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-f2521438dd60d9a7"></a>
### `tools/prepare_dbt_deployment.py`

Provenance : opérateur. Empreinte : `cddfea0c0b67cffa146088d749fdbdd9829d8dbf600427b462d7d5028d113d45`.

Imports locaux : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

Appels via imports résolus : [src/harness/config.py](#script-b6826be6fc7f4175)<br>[src/harness/connectors/__init__.py](#script-cdeac9e8c81026b2)<br>[src/harness/data/sources.py](#script-a2f58e7b07668585)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200).

<a id="script-175e755d33b5f18b"></a>
### `tools/product_api_schema.py`

Provenance : opérateur. Empreinte : `8ab0e42d64c7115ca2460223e2bcc3a9927b2edf9ffccec64cd05ba9b14597c7`.

Imports locaux : [src/harness/product/api_schema.py](#script-39fa81ff610b3dd8).

Appels via imports résolus : [src/harness/product/api_schema.py](#script-39fa81ff610b3dd8).

<a id="script-a3a003342641154d"></a>
### `tools/product_native_probe.py`

Provenance : opérateur. Empreinte : `94fd2b5772cd07e616625740082af6c3fbf6e9226d1c81eae4ece271720d8ebd`.

Imports locaux : [src/harness/product/native_claude_probe.py](#script-3b60a7eddb5a5170)<br>[src/harness/product/native_probe.py](#script-97a15d8b902d151e).

Appels via imports résolus : [src/harness/product/native_claude_probe.py](#script-3b60a7eddb5a5170)<br>[src/harness/product/native_probe.py](#script-97a15d8b902d151e).

<a id="script-c517d8567640a7c7"></a>
### `tools/qualify_clients.py`

Provenance : opérateur. Empreinte : `350169f20961af3ab1840895b99f1f4aaebfb7002f124ec6d6b84f79ea75460d`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.Popen` (ligne 160), `subprocess.run` (ligne 190).

<a id="script-8e82a92fc1cc5f7c"></a>
### `tools/qualify_context_delivery.py`

Provenance : opérateur. Empreinte : `4be6b45fe197b93f6a49548f25f7260135481d7889c2cf30353983192ccfaae2`.

Imports locaux : [src/harness/__init__.py](#script-a86bdfa0ae877eff)<br>[src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

Appels via imports résolus : [src/harness/compat/__init__.py](#script-96312427ded9dc98)<br>[src/harness/context/__init__.py](#script-4131be6a7fd69b4a)<br>[src/harness/core/__init__.py](#script-89ebba7c5c99225b)<br>[src/harness/data/__init__.py](#script-022aa6089ce272f8)<br>[src/harness/graph/__init__.py](#script-2154e57fcca6e200)<br>[src/harness/transports/mcp.py](#script-2ff62eaba8d95326)<br>[src/harness/transports/schema_compaction.py](#script-a0b110bb5d79ae08)<br>[src/harness/transports/tool_names.py](#script-697add53063956dd).

<a id="script-68f9897605748ff3"></a>
### `tools/qualify_mcp_approval.py`

Provenance : opérateur. Empreinte : `c44cb7cfb12049441ff6c8c21d5aba7fb794744a04efdf5051b918ff98d18a27`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.Popen` (ligne 90), `subprocess.run` (ligne 232), `subprocess.run` (ligne 261), `subprocess.run` (ligne 269).

<a id="script-dd476fe8da4880b8"></a>
### `tools/qualify_methodology_behavior.py`

Provenance : opérateur. Empreinte : `1490a9323bb94c46c985a82eced9292dc210db897fc2f3118a13d1a7bff0bb1d`.

Imports locaux : [src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Appels via imports résolus : [src/harness/knowledge/identity.py](#script-2d2da87dee9a268b)<br>[src/harness/product/identity_operator.py](#script-1191cf892c171456)<br>[src/harness/product/native_events.py](#script-8f024e4b3d3d5438)<br>[src/harness/relations/__init__.py](#script-c0df08460dc5e18f).

Frontières à résoudre à l’exécution : `httpx.Client` (ligne 918).

<a id="script-a91ec432268278a3"></a>
### `tools/qualify_native_boundary.py`

Provenance : opérateur. Empreinte : `e65c7dac450b7843d67ecfa25d6ae3c9e4e6f995da447be99d8ca62478478c04`.

Imports locaux : [src/harness/clients/security.py](#script-51be9a37b7041988).

Appels via imports résolus : [src/harness/clients/security.py](#script-51be9a37b7041988).

<a id="script-d3d15ecd873dfa5f"></a>
### `tools/qualify_product_container.py`

Provenance : opérateur. Empreinte : `99eb8ec74261319b78aac29393f80f54fd785f9a793fb356de2451ef6a3d8398`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 39), `__import__` (ligne 123).

<a id="script-04b2d8e744a83466"></a>
### `tools/qualify_product_installation.py`

Provenance : opérateur. Empreinte : `85072f74f94a950cf3223d475b7e10a675e97d705d86b1363abc5fd0abcaf1f5`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 39), `subprocess.Popen` (ligne 110), `subprocess.run` (ligne 181), `socket.socket` (ligne 212), `subprocess.run` (ligne 231), `socket.socket` (ligne 261).

<a id="script-109a7edb17a74bc0"></a>
### `tools/qualify_product_postgres.py`

Provenance : opérateur. Empreinte : `9000b4eb996dedad426545851b59b6bc14f28a0c963a5bd50f736f8518bdebc5`.

Imports locaux : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_admin.py](#script-17e7bfa08999d30d)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Appels via imports résolus : [src/harness/assessment/collectors.py](#script-84bd951b7e566719)<br>[src/harness/product/config.py](#script-22c2678c8dd7f60a)<br>[src/harness/product/runtime_bridge.py](#script-09cba43e76791fbf)<br>[src/harness/product/store.py](#script-f16c3bfaf11e8a77)<br>[src/harness/product_admin.py](#script-17e7bfa08999d30d)<br>[src/harness/product_release.py](#script-e2e0fc53c6754940).

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 149), `subprocess.run` (ligne 160), `subprocess.run` (ligne 170).

<a id="script-a8cc8225598bd365"></a>
### `tools/qualify_shared_persistence.py`

Provenance : opérateur. Empreinte : `9eb1346dd76c72ef66f44030924664f818c7317d87bf888b4b4860425650968d`.

Imports locaux : —.

Frontières à résoudre à l’exécution : `subprocess.run` (ligne 106), `subprocess.run` (ligne 122), `subprocess.run` (ligne 145).

<a id="script-8855f069b64c9429"></a>
### `tools/source_inventory.py`

Provenance : opérateur. Empreinte : `92440c83f3c19b5b30a62a2ca0c2eed8b13f65a82cbeb13a2d8447dabadd22cc`.

Imports locaux : —.
