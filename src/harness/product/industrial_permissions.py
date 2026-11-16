"""Closed permissions for the product's human and model boundaries."""
from __future__ import annotations

PERMISSIONS = {
 'product.admin': 'Administrer le produit',
 'profile.manage': 'Administrer les profils d’autorisation',
 'identity.manage': 'Administrer les affectations des comptes',
 'workspace.manage': 'Administrer les espaces autorisés',
 'verification.profile.manage': 'Choisir le profil de vérification',
 'conversation.read': 'Consulter les conversations autorisées',
 'conversation.execute': 'Converser avec les sources autorisées',
 'conversation.share': 'Partager une conversation autorisée',
 'conversation.rename': 'Renommer sa conversation',
 'conversation.delete': 'Supprimer sa conversation',
 'connection.use': 'Utiliser et gérer sa connexion modèle autorisée',
 'source.activate': 'Activer une source protégée autorisée',
 'knowledge.propose': 'Autoriser les propositions de l’IA',
 'knowledge.accept': 'Accepter ses propositions',
 'knowledge.consult': 'Consulter les connaissances autorisées',
 'knowledge.exploit.personal': 'Exploiter ses connaissances personnelles',
 'knowledge.exploit.certified': 'Exploiter les connaissances certifiées',
 'knowledge.review': 'Examiner les connaissances à certifier',
 'knowledge.certify': 'Certifier une connaissance',
 'knowledge.policy.manage': 'Définir la diffusion des connaissances',
 'knowledge.withdraw': 'Retirer une certification',
 'knowledge.archive': 'Archiver une connaissance',
 'document.read': 'Lire les documents autorisés',
 'document.upload': 'Partager des documents dans une conversation',
 'document.extract': 'Préparer la lecture des documents',
 'document.write': 'Créer et versionner des documents Markdown dans la conversation',
 'document.render': 'Produire des PDF dans la conversation',
 'source.inspect': 'Consulter les objets sources',
 'source.sample': 'Consulter un échantillon autorisé',
}
VIEWER = frozenset({'conversation.read','knowledge.consult','document.read','source.inspect'})
USER = VIEWER | frozenset({'conversation.execute','conversation.share','conversation.rename','conversation.delete',
 'connection.use','source.activate','knowledge.propose',
 'knowledge.accept','knowledge.exploit.personal','knowledge.exploit.certified',
 'document.upload','document.extract','document.write','document.render','source.sample'})
STEWARD = frozenset({'knowledge.consult','knowledge.review','knowledge.certify',
 'knowledge.policy.manage','knowledge.withdraw','knowledge.archive'})
TEMPLATES = {
 'admin': ('Admin', frozenset({'product.admin','profile.manage','identity.manage','workspace.manage',
                            'verification.profile.manage'}) | USER),
 'user': ('User', USER),
 'viewer': ('Viewer', VIEWER),
 'steward': ('AI Steward', STEWARD),
}


def validate_permissions(values):
    if not isinstance(values,(tuple,list,set,frozenset)) or len(values)>len(PERMISSIONS) or any(
            not isinstance(value,str) or value not in PERMISSIONS for value in values):
        raise ValueError('Unknown product permission')
    if len(set(values)) != len(values):
        raise ValueError('Duplicate product permission')
    return tuple(sorted(set(values)))
