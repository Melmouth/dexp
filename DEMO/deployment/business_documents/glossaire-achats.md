# Glossaire achats

Une commande comporte un en-tête et des lignes : `purchase_order` et
`purchase_order_item`. Les réceptions se trouvent dans `goods_receipt` et
`goods_receipt_item`, les factures dans `invoice` et `invoice_item`, et les
règlements dans `payment`.

Silver conserve les identités et les relations métier. Les tables de liaison
permettent notamment de rapprocher factures, commandes, réceptions et paiements.
Une liaison peut répartir un montant entre plusieurs lignes ; sa présence ne
permet pas de supposer une correspondance un pour un.

Gold publie les faits de restitution dans `pbi_schema` et les vues destinées à
la consultation dans `exposure_schema`. Les définitions du modèle sémantique,
les transformations et leurs dépendances sont disponibles dans le catalogue
ETL. Une définition de mesure décrit un calcul ; son résultat doit être mesuré
sur les données autorisées.
