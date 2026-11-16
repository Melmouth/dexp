# Devises et rapprochements

Les documents portent leur monnaie d'origine. Silver expose `exchange_rate`
avec une date, une monnaie de départ, une monnaie d'arrivée, un taux et sa
provenance. Les faits Gold proposent les montants source et les montants
consolidés en euros lorsqu'un taux applicable existe.

Pour les lignes de facture, `net_amount`, `tax_amount` et `gross_amount`
représentent respectivement le hors taxe, la taxe et le total. Les colonnes
`net_amount_eur`, `tax_amount_eur`, `gross_amount_eur` et `exchange_rate`
permettent d'examiner la conversion. Une valeur manquante ne vaut ni zéro ni un
taux implicite. Les avoirs ont des montants signés.

Les allocations facture-commande, facture-réception, paiement-facture et les
répartitions comptables ont leurs propres granularités. Vérifier les clés,
montants et soldes de chaque relation avant de sommer plusieurs faits. Les
arrondis monétaires doivent être comparés à la précision des montants stockés.
