from dataclasses import dataclass
from enum import Enum


class Kind(str, Enum):
    TRANSIENT = "transient"
    QUOTA = "quota"
    PERMANENT = "permanent"
    ACCESS = "access"
    REFUSAL = "refusal"
    # Panne de la machine locale : outil local qui ne se lance pas ou s'arrête net, disque inaccessible.
    MACHINE = "machine"


class Failure(Exception):
    """Échec classé : la classe décide de la suite (nouvel essai, bascule ou arrêt).

    replay : le même geste peut être refait sans doublon.
    wait : attente demandée par le service (en-tête Retry-After), en secondes.
    unavailable : la voie ne sait pas faire ce geste ici, on passe à la suivante.
    switch : la bascule vers une autre voie est permise. Un 429, un 5xx ou un délai
    dépassé du site visé la coupe : la panne vient du site, pas de la voie. Une autre
    voie viendrait aussi d'une autre adresse IP pour passer la limite du site.
    domain : rempli quand le site refuse tout accès (401, 403, 451, page de défi).
    Le refus vaut alors pour tout ce domaine, pas pour une seule URL.
    """

    def __init__(self, kind: Kind, reason: str, *, replay: bool = True, wait: float = 0,
                 unavailable: bool = False, switch: bool = True, domain: str = ""):
        super().__init__(reason)
        self.kind = kind
        self.reason = reason
        self.replay = replay
        self.wait = wait
        self.unavailable = unavailable
        self.switch = switch
        self.domain = domain


@dataclass
class Page:
    url: str
    title: str
    text: str
    links: list[str]
    backend: str = ""
