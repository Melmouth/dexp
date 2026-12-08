# Connaissances métier

[Documentation](../README.md) · [Architecture](../ARCHITECTURE/README.md)

Le KM conserve des annotations pour interpréter les données et des relations
versionnées pour les rapprocher. Il sépare proposition, acceptation personnelle
et certification. Une mesure, une déclaration de connecteur et une règle métier
certifiée restent des objets de nature différente.

## Annotations et périmètres

Une annotation associe une conclusion courte, une catégorie fixe, un périmètre
explicite et des preuves séparées. Elle peut concerner un schéma, une table, une
colonne ou une **population de données**, selon le contrat de l’outil utilisé.
Les identités historiques de portée source restent conservées.

| Périmètre | Application |
|---|---|
| Schéma | Règle ou interprétation commune aux objets de ce schéma |
| Table | Conclusion applicable à l’objet dans son ensemble |
| Colonne | Interprétation d’un champ identifié |
| Données (`data`) | Conclusion limitée à une population, une valeur ou une période définie par des conditions ; une colonne peut aussi être précisée |

Le périmètre `data` exige une ressource exacte et des conditions typées. Le langage
déclaratif conserve comparaisons, conjonctions, disjonctions, négations, valeurs
nulles et bornes de dates ; il n’accepte pas du SQL libre. Ses références portent
sur la seule ressource annotée. Par exemple, un constat sur les fournisseurs non
supprimés porte sur `is_deleted = false`, sans devenir une règle applicable à tous
les fournisseurs. Déclarer ce filtre ne prouve ni la présence de ses colonnes ni
une mesure : les contrôles correspondants restent dans les preuves.

Le périmètre complet participe à l’identité et à la déduplication. Une correction
ou une réanalyse ne peut pas transformer silencieusement une population filtrée
en règle de table. Une découverte partagée peut signaler l’existence d’un périmètre
de données sans révéler ses valeurs ; sa lecture détaillée recontrôle les droits.

| Catégorie | Usage |
|---|---|
| `warning` | Point de vigilance ou risque d’interprétation |
| `rule` | Règle métier et conditions d’application |
| `deprecation` | Objet obsolète ou à ne plus utiliser |
| `alias` | Terme métier et correspondance de noms |
| `tip` | Conseil d’utilisation |
| `correction` | Documentation erronée ou trompeuse |

Le titre est limité à 120 caractères. La conclusion vise 30–60 mots et ne dépasse
pas 100 mots ni 800 caractères. Références, mesures, réserves détaillées et reçus
sont conservés dans `evidence`. Les identifiants d’exécution n’appartiennent pas à
la conclusion. Un TODO, un score temporaire ou une simple volumétrie ne remplace
pas un constat réutilisable. Les anciennes versions restent lisibles sans être
réécrites pour satisfaire les limites des nouvelles propositions.

## Proposer sans multiplier les doublons

Le modèle et les suites préparées par le serveur peuvent proposer une connaissance
si le demandeur possède `knowledge.propose`. Le demandeur est la personne ayant
lancé la tâche, y compris dans une conversation partagée. **Aucun encart d’accord
n’est nécessaire dans le chat** pour ce dépôt privé.

Le parcours consulte l’existant avant le dépôt. `doc_lookup(for_proposal=true)`
et les lectures de relations prévues à cet effet peuvent inclure les brouillons
autorisés du demandeur, sans les rendre exploitables. Une recherche textuelle
vide ou limitée ne prouve pas l’absence de connaissance. Une recherche filtrée
n’est pas assimilée à une comparaison complète du périmètre.

Le serveur refait une comparaison transactionnelle lors de la proposition :

- un doublon exact renvoie l’objet existant, sans nouvelle version ni notification ;
- une variante proche renvoie `comparison_required` et les versions à comparer ;
- le nouveau dépôt doit expliquer sa différence avec `novelty_reason` et préciser
  les `compared_versions` attendues. Il ne fusionne pas automatiquement deux règles.

Pour une annotation, l’identité comprend périmètre, catégorie et conclusion
normalisée sans effacer les nombres ou les négations. Pour une relation, elle
comprend la définition analytique complète. La détection de ressemblances est
une aide, pas une preuve d’équivalence sémantique universelle. Plusieurs faits
indépendants sur la même table peuvent donc être conservés.

Les faits préparés automatiquement proviennent des producteurs structurés pris
en charge : attribution, multiplication ou absence de correspondance d’une
relation, doublons, valeurs manquantes. Une jointure retenue peut déjà porter le
fait d’attribution ; ses conséquences analytiques distinctes peuvent justifier
une annotation. La lecture de SQL ou de statistiques de fichier ne garantit pas,
à elle seule, une extraction automatique de toutes les règles métier.

## Décisions humaines et diffusion

| État | Décision | Utilisation |
|---|---|---|
| Proposition | Dépôt par l’IA autorisée ou son parcours serveur | À valider ; aucune exploitation métier |
| Personnelle | Acceptation de la révision exacte par le demandeur | Ce demandeur, dans ses conversations privées du même espace |
| Certifiée | Certification de la révision acceptée par un steward | Selon la politique de cette connaissance, les destinataires de l’espace et leurs accès source |
| Historique non validée | Reprise sans preuve suffisante des décisions antérieures | Consultation et revue autorisées ; aucune exploitation implicite |
| Refusée ou retirée | Décision humaine conservée dans l’historique | Une proposition refusée n’est pas exploitable ; un retrait de certification ferme sa diffusion certifiée |

La politique et son périmètre sont enregistrés avec la connaissance et modifiables
par les acteurs autorisés. Certifier rend la version disponible à son audience
autorisée ; cela n’ouvre ni source supplémentaire ni conversation privée. Un
administrateur n’est pas automatiquement steward.

Une certification exige une audience de consultation non vide. L’écran affiche
séparément qui peut consulter et qui peut exploiter la connaissance avec l’IA.
« Certifier pour cet espace » ouvre une fenêtre de confirmation au premier plan,
avec cette audience. Seul « Confirmer la certification » enregistre la décision.
Une erreur reste visible dans cette fenêtre ; une modification concurrente
impose de revenir à la fiche et de relire sa version actuelle.
Une audience d’exploitation vide rend la diffusion certifiée consultable sans
usage par l’IA. La voie personnelle reste distincte : le demandeur peut exploiter
sa version acceptée dans son fil privé s’il conserve les permissions correspondantes,
même après retrait de la certification. L’audience `*`
désigne les membres autorisés de cet espace ; elle ne contourne jamais leurs
droits sur les sources. Choisir une audience pendant la certification exige
aussi le droit de modifier les politiques. Le choix et la certification sont
enregistrés dans une seule transaction ; un conflit ne publie rien.
La politique par défaut de l’espace est copiée à la création de la connaissance.
La modifier ne change pas les audiences déjà enregistrées.

**Mes propositions** reste accessible indépendamment des conversations sources,
même lorsqu’elles ont été supprimées. Les annotations et relations suivent le
même cycle humain. La fiche KM affiche état, révision, périmètre et audience ;
la version publiée reste distincte du dernier brouillon.
La liste et la fiche se rafraîchissent sans écraser une saisie en cours ; un
conflit demande de relire la version actuelle. Une version historique est
réautorisée avant sa réouverture et pendant son affichage.

Une modification de contenu crée une nouvelle révision à accepter puis certifier.
Les contrôles de concurrence refusent une décision portant sur une révision
périmée. La loupe lance un réexamen privé de la version ciblée, avec un compte
actuellement autorisé. Elle ne change pas implicitement sa catégorie, sa portée,
son demandeur ou son état d’acceptation. Si le fil de réexamen a été supprimé,
un nouveau réexamen peut être ouvert sans changer de fournisseur implicitement.

Le statut du réexamen distingue son exécution de son résultat : bloqué, partiel,
contrôle réalisé, contradiction observée ou résultat non qualifié. Une ancienne
tâche terminée sans reçu de vérification reste non qualifiée. Une mesure de
cardinalité porte sur la population observée ; elle ne certifie pas une règle
universelle. Les annotations en texte libre nécessitent toujours une revue de
leurs affirmations, même si leur investigation a produit des observations.

Un destinataire en lecture seule peut lire une conversation utilisant des
connaissances certifiées qu’il est autorisé à consulter, sans permission
d’exploitation par l’IA. Pour contribuer à cette conversation, il lui faut les
droits d’exécution et d’exploitation correspondants. Les restrictions restent
identiques que le partage précède ou suive l’utilisation des connaissances.

Une connaissance personnelle employée dans une analyse limite sa diffusion :
partage, exports, recherches et plans de jointure appliquent l’autorité courante.
Les preuves séparées ne constituent jamais une acceptation ou une certification.

## Relations complètes

Une relation conserve ensemble ses ressources, rôles, toutes ses clés, conditions,
grains, cardinalité attendue, temporalité et provenance. Son résumé court ne
remplace pas sa définition. Relier un événement à une version historique peut
exiger simultanément une identité, une organisation, une date compatible et
l’absence de suppression ; retirer une condition change la relation.

`km_list(format="versioned")` donne les définitions et révisions complètes.
`validate_join` vérifie les conditions prises en charge, les grains, les lignes
sans correspondance et les multiplicités. Une clé physique ou déclarée peut
fournir une hypothèse ; elle doit encore être contrôlée dans les données. Un grain
absent reste un argument à déterminer, un jeu vide ou une mesure impossible reste
une limite. Un contrôle réussi ne garantit pas les données futures ni toute la
population filtrée par les autres étapes d’un ETL.

Lorsque le contrôle le permet, il fournit une assistance liée à la définition,
aux preuves, à l’acteur, au fil et à l’état source. `km_add` la revérifie avant le
dépôt. Les différences de rôles, de conditions ou de temporalité ne sont pas
supprimées pour faire disparaître un voisin de comparaison.

### Cardinalité attendue et cardinalité observée

La fiche d’une relation présente séparément :

- **Attendue** : la règle déclarée dans cette version, ou « Non définie » pour
  `unknown`. Une cardinalité inconnue n’empêche pas la découverte d’un chemin.
- **Observée** : le résultat d’un contrôle enregistré par le serveur, avec sa
  date, ses ressources, ses grains, ses conditions et ses populations mesurées.
  Un texte de preuve fourni par le modèle ne suffit pas à produire cet affichage.
- **Qualification** : absence de contrôle, résultat mesuré, contrôle non concluant,
  contradiction ou contrôle d’une version antérieure. Une observation `1:1` est
  compatible avec une règle `N:1` ; une observation `1:N` la contredit.

Le contrôle porte sur les données visibles dans son instantané, pas sur les
données futures. Il ne certifie pas la règle métier. Modifier la définition crée
une autre version : une ancienne mesure reste historique et n’est pas transférée
comme preuve de la nouvelle version.

**Compléter la cardinalité** ouvre le réexamen privé existant pour le demandeur
autorisé. Ce parcours est aussi disponible pour sa dernière relation déjà
acceptée ou certifiée si la cardinalité reste inconnue. Pour compléter cette
relation acceptée, l’IA conserve la définition, peut renseigner les grains encore
absents, contrôle l’hypothèse avec `validate_join`, puis soumet l’assistance exacte
à `km_add`. Aucune cardinalité n’est déduite automatiquement pour réécrire le KM.
Si l’hypothèse n’est pas étayée, la relation peut rester non définie.

La complétion crée une proposition du **même objet**, à accepter puis à certifier.
Les versions personnelle et publiée précédentes restent utilisées jusqu’aux
décisions humaines correspondantes. Les droits, la révision ciblée, les conflits
de modification et les doubles clics sont contrôlés par le parcours de réexamen.

Le plan déclaratif d’`execute_sql` référence les révisions exactes et recontrôle
les relations dans l’instantané d’analyse. Une agrégation ambiguë ou multipliant
les lignes est refusée dans ce parcours. Cela ne constitue pas une vérification
sémantique universelle de tout SQL libre. Aucune fédération entre sources n’est
supposée ; le modèle ne peut pas contourner une limitation par un programme.

Les actualisations de catalogue conservent le KM. Sa sauvegarde, sa reprise et
sa rétention suivent le [guide d’exploitation](../INSTALLATION/OPERATIONS.md).

Voir [les outils](TOOLS.md), [l’orchestration](ORCHESTRATOR.md),
[les preuves](EVIDENCE.md) et [les droits](../INSTALLATION/ACCESS.md).
