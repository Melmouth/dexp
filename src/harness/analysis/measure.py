"""Typed measurement states shared by analytical services and their consumers.

An unavailable quantity has no numeric value. Applicability, observation,
approximation and population coverage remain independent facts.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Optional


@dataclass(frozen=True)
class Measure:
    """Une grandeur, et ce qu'on sait de la façon dont elle a été obtenue.

    ``value`` est ``None`` dès que la grandeur n'est pas exploitable : il
    n'existe aucun chemin produisant un nombre dont on ignore s'il a été
    mesuré.

    ``measured`` répond à « a-t-on su mesurer ? », ``applicable`` à « y
    avait-il quelque chose à mesurer ? ». Les deux sont distincts parce que
    leurs conséquences le sont : une dimension sans objet ne pénalise pas
    une couverture, une dimension non mesurée si.

    ``approximate`` est un drapeau **collant** : il se propage par OU à
    travers toute agrégation. Une seule approximation dans une chaîne de
    calcul rend l'ensemble approximatif, et le dire est le minimum.

    ``population`` et ``sampled_from`` portent le dénominateur. Une moyenne
    sur 12 valeurs parmi 4 000 doit être distinguable d'une moyenne sur
    4 000 — c'était indiscernable dans `aggregate_rows`, et c'est le genre
    d'omission qui transforme une mesure en impression.
    """

    value: Optional[float]
    measured: bool
    applicable: bool = True
    reason: str = ""
    source: str = ""
    approximate: bool = False
    population: Optional[int] = None
    sampled_from: Optional[int] = None

    def __post_init__(self) -> None:
        # Invariants structurels : ils rendent impossibles, par
        # construction, les états que le harnais produisait par accident.
        if self.measured and self.applicable and self.value is None:
            raise ValueError(
                "une mesure réussie doit porter une valeur — utiliser indeterminee() pour l'absence de mesure"
            )
        if not self.measured and self.value is not None:
            raise ValueError(f"une mesure non faite ne peut pas porter de valeur : value={self.value!r}")
        if not (self.measured and self.applicable) and not self.reason:
            raise ValueError(
                "un état autre que « mesuré » exige un motif — sans lui, "
                "le lecteur ne sait pas s'il manque une donnée ou s'il n'y "
                "avait rien à mesurer"
            )

    @property
    def counts(self) -> bool:
        """La mesure doit-elle peser dans un calcul agrégé ?"""
        return self.measured and self.applicable

    @property
    def partial(self) -> bool:
        """La mesure ne porte-t-elle que sur une partie de la population ?"""
        return (
            self.sampled_from is not None
            and self.population is not None
            and self.sampled_from < self.population
        )

    def rendu(self, unite: str = "", decimales: int = 1) -> str:
        """Texte court et honnête — jamais un nombre à la place d'un trou."""
        if not self.applicable:
            return f"sans objet ({self.reason})" if self.reason else "sans objet"
        if not self.measured:
            return f"non mesuré ({self.reason})" if self.reason else "non mesuré"
        texte = f"{self.value:.{decimales}f}{unite}"
        if self.approximate:
            texte += " (approché)"
        if self.partial:
            texte += f" — sur {self.sampled_from}/{self.population}"
        return texte


def mesuree(
    value: float,
    *,
    source: str = "",
    approximate: bool = False,
    population: Optional[int] = None,
    sampled_from: Optional[int] = None,
) -> Measure:
    """Une grandeur effectivement obtenue. ``value`` peut valoir zéro."""
    return Measure(
        value=float(value),
        measured=True,
        applicable=True,
        source=source,
        approximate=approximate,
        population=population,
        sampled_from=sampled_from,
    )


def indeterminee(reason: str, *, source: str = "") -> Measure:
    """On n'a pas su mesurer. Motif obligatoire."""
    if not reason:
        raise ValueError("indeterminee() exige un motif")
    return Measure(value=None, measured=False, applicable=True, reason=reason, source=source)


def sans_objet(reason: str, *, source: str = "") -> Measure:
    """Il n'y avait rien à mesurer, et c'est un fait constaté.

    À n'employer que lorsque l'absence d'objet est **établie**, jamais
    supposée : écarter une dimension allège le dénominateur d'un score et
    constitue donc le traitement le plus favorable. L'accorder sur une
    supposition revient à récompenser ce qu'on n'a pas vérifié.
    """
    if not reason:
        raise ValueError("sans_objet() exige un motif")
    return Measure(value=None, measured=True, applicable=False, reason=reason, source=source)


def ratio(
    numerateur: Optional[int],
    denominateur: Optional[int],
    *,
    source: str = "",
    motif_sans_denominateur: str = "",
) -> Measure:
    """Quotient sûr : jamais de division par zéro déguisée en zéro.

    Un dénominateur nul ou inconnu rend la mesure indéterminée. Le réflexe
    courant — ``x / y if y else 0.0`` — fabrique un zéro qui se lit comme
    « aucun problème » : c'est ainsi qu'une vérification d'orphelins sur
    une table vide passait pour conforme.
    """
    if numerateur is None or denominateur is None:
        return indeterminee("numérateur ou dénominateur inconnu", source=source)
    if denominateur <= 0:
        return indeterminee(motif_sans_denominateur or "dénominateur nul — quotient indéfini", source=source)
    return mesuree(numerateur / denominateur, source=source, population=denominateur)


def agreger(mesures: Iterable[Measure]) -> tuple[list[Measure], bool]:
    """Sépare ce qui compte du reste, et propage le drapeau d'approximation.

    Retourne ``(retenues, approche)``. ``approche`` est vrai dès qu'une
    seule des mesures retenues l'est — c'est le caractère collant du
    drapeau : une chaîne de calcul n'est jamais plus exacte que son
    maillon le plus approximatif.
    """
    mesures = list(mesures)
    retenues = [m for m in mesures if m.counts]
    return retenues, any(m.approximate for m in retenues)


def marquer_approche(m: Measure, raison: str) -> Measure:
    """Rend une mesure approximative en conservant tout le reste."""
    if not m.counts:
        return m
    motif = f"{m.reason} ; {raison}" if m.reason else raison
    return replace(m, approximate=True, reason=motif)
