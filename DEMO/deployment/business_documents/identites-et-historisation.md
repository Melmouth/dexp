# Identités et historisation

Les identifiants source et les identifiants métier sont distincts. Silver expose
`source_identity_map`, `entity_identity` et `entity_lineage` pour examiner les
rapprochements et leur provenance. L'égalité de deux libellés ne prouve pas que
les entités sont identiques.

Les dimensions et documents peuvent avoir plusieurs versions. Vérifier leurs
colonnes de validité et utiliser la date pertinente du fait pour déterminer la
version applicable. Les commandes, factures et paiements n'utilisent pas
nécessairement la même date métier.

Les rattachements organisationnels et les droits par organisation sont des
relations à part entière. Les groupes de fournisseurs, sociétés, établissements
et centres de coût doivent être identifiés avant d'agréger les montants. Un
nombre de lignes après jointure peut augmenter lorsque plusieurs versions ou
plusieurs répartitions satisfont les conditions.
