# Console métier

Le produit utilise une composition fermée du fork T3 décrit dans [UPSTREAM.md](UPSTREAM.md).
Les composants métier sont communs au navigateur et à Electron. Les moteurs,
connexions aux sources et états métier restent sur le backend distant.

Voir l’[usage métier](../../docs/FUNCTIONNALS/USAGE.md), le
[déploiement](../../docs/INSTALLATION/DEPLOY.md) et les
[interfaces d’architecture](../../docs/ARCHITECTURE/INTERFACES.md).

## Construire et vérifier

Node 24.14 ou ultérieur et npm sont requis sur le poste de construction.

```sh
npm ci --ignore-scripts
npm run build
npm test
npm run test:e2e
npm run test:renderer
npm run test:sessions
npm run test:demo
npm run licenses
```

La version produit est générée depuis `../../src/harness/product_manifest.json`.
Le build web est écrit dans `dist/web`, à servir par le backend sous `/console/`.
Le build bureau est écrit dans `dist/desktop`. Il ne charge aucun service,
outil ou gestionnaire IPC de la composition de développement amont.

## Profil bureau administré

Installer un fichier `harness-backend.json` à côté de l'archive de l'application
(dans son répertoire `resources`), ou définir `HARNESS_DESKTOP_PROFILE` vers un
fichier administré. Ce fichier ne contient aucun secret.

```json
{
  "server_url": "https://harness.example.invalid",
  "external_link_origins": []
}
```

`server_url` désigne une origine HTTPS, sans chemin, query, fragment ou credential.
Les liens externes nécessitent une origine HTTPS explicitement approuvée.
Le fichier ne permet ni commande, ni moteur local, ni modification de permissions.
Le profil reste une responsabilité de déploiement opérateur.

L'authentification produit ouvre le navigateur système, compare un code visible
puis échange une preuve à usage unique depuis le processus principal. Le cookie
produit est HttpOnly ; aucun jeton OIDC ou fournisseur n'est exposé au renderer.
Les comptes fournisseurs et leur authentification native restent dans les workers
privés du backend. L'application ne démarre ni WSL, ni base, ni serveur local.

## Recette et distribution

Le test navigateur construit utilise un serveur de fixtures et ne contacte ni
source client, ni compte fournisseur. Les résultats sont enregistrés dans
`dist/qualification`. `HARNESS_ELECTRON_QUALIFICATION=1 npm run test:sessions` ajoute le
client Electron construit, lancé avec sandbox et connecté par CDP local.
Le lanceur Electron de Playwright ajoute `--no-sandbox` sous Linux et n'est donc
pas utilisé pour cette recette. Les flags d'affaiblissement sont refusés par le produit.

Un runtime Electron doit être installé explicitement avant le packaging :
`node node_modules/electron/install.js`. Le packaging Linux utilise
`npm run dist:desktop:linux`. NSIS exige un hôte Windows ou l'environnement Wine
de construction documenté par electron-builder. Les binaires de qualification
non signés et les tests sur fixtures ne constituent pas une release commerciale
ni une recette sur Windows réel.

La distribution exige les gates fournisseur et plateforme du manifeste produit,
une signature d'éditeur et la configuration de l'identité/réseau du client.
Fermer ou désinstaller l'application ne supprime ni tâche distante, ni connaissance,
ni compte fournisseur. Le canal d'update T3 est absent de cette composition ;
les versions client et serveur suivent le manifeste et le processus produit.

La recette Windows portable est définie dans
`../../tests/e2e/windows-desktop.cjs`. Elle utilise un répertoire de qualification
neuf, un contrôleur Node portable vérifié et un serveur HTTP de fixtures sur le
loopback Windows. Aucun installateur, compte réel ou profil existant n'est utilisé.
L'état dédié n'est accepté par le binaire que si
`HARNESS_DESKTOP_QUALIFICATION=1`, si `HARNESS_DESKTOP_QUALIFICATION_STATE` est un
chemin absolu sans symlink et si ce répertoire contient uniquement le marqueur
`.harness-qualification-state` avec le contenu
`data-harness-qualification-state-v1` suivi d'un saut de ligne. Ce mécanisme ne
modifie pas le profil normal de l'application.
