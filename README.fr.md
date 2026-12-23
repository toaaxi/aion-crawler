<img src="docs/logo.svg" alt="Logo AION" width="96" align="right">

# AION Crawler

**AION Crawler est un outil libre en ligne de commande, écrit en Python. Il lit des pages web publiques, cherche sur le web, parcourt un site, lit les flux RSS et les plans de site. La recherche et le parcours d'un site ont une voie de secours. Il respecte toujours robots.txt.**

Il sert aux développeurs, aux créateurs et aux agents IA qui veulent le texte propre d'une page publique.

> Version 0.1, au tout début. Les commandes peuvent encore changer. Voir [ce qui est testé et ce qui ne l'est pas](#ce-qui-est-testé-et-ce-qui-ne-lest-pas).

Le README anglais fait foi. Cette page en est un résumé.

[English version](README.md) · [Architecture, en anglais](docs/architecture.md)

## Démarrer en 60 secondes

Il faut Python 3.10 ou plus récent, et Git. Le paquet n'est pas encore sur PyPI.

```bash
git clone https://github.com/toaaxi/aion-crawler.git
cd aion-crawler
python -m venv .venv
```

Active l'environnement : `.venv\Scripts\activate` sous Windows, `source .venv/bin/activate` sous macOS ou Linux. Puis :

```bash
python -m pip install -e ".[crawlee]"
python -m aion_crawler fetch https://example.com
```

Aucun compte et aucune clé ne sont nécessaires pour lire une page, un site, un flux ou un plan de site.

## Les commandes

| Commande | Ce qu'elle fait | Voies, dans l'ordre |
|---|---|---|
| `fetch <url>` | lire une page publique | `http_simple`. `apify` pour les réseaux sociaux seulement |
| `search "<requête>"` | chercher des liens | `agent_reach`, puis `firecrawl` |
| `crawl <url> --max-pages N` | parcourir un site | `crawlee`, puis `http_simple`. `apify` pour les réseaux sociaux seulement |
| `feed <url> --max-items N` | lire un flux RSS ou Atom | `http_simple` |
| `sitemap <url> --max-items N` | lister les pages d'un site | `http_simple` |
| `retry [--dry-run]` | rejouer la file des échecs | celles du geste d'origine |
| `doctor` | dire ce qui marche, ce qui manque et comment l'activer | aucune, sans réseau |

La sortie est en Markdown, ou en JSON avec `--format json`.
Codes de sortie : 0 succès, 1 échec, 2 résultat partiel ou commande mal écrite, 130 interruption.
L'aide, les messages et les clés JSON sont en anglais. Les commentaires du code sont en français.

## Ce qui se passe en cas de panne

- **Bascule** : si une voie tombe en panne, la suivante répond. En pratique, cela vaut pour `search`, et pour `crawl` quand Crawlee manque ou tombe en panne.
- **Retour** : après 3 pannes de suite, la voie se repose 10 minutes. Un seul appel vérifie ensuite sa santé. S'il réussit, elle redevient la voie principale.
- **Nouveaux essais** : 2, 4, puis 8 secondes d'attente, plus un délai au hasard.
- **Reprise** : un crawl coupé reprend avec la même commande.
- **File des échecs** : `retry` rejoue les pannes, jamais un refus. La commande peut tourner dans une tâche planifiée.

Si le site lui-même est lent ou en panne, l'outil attend et réessaie. Il ne change pas de voie, car ce serait contourner la limite du site. `fetch` n'a donc pas de voie de secours, mais de nouveaux essais et la file des échecs.

## Ce qu'il refuse, toujours

Ces règles sont dans le code. Aucune option ne les coupe.

- Il respecte robots.txt et envoie 1 requête par seconde au plus par site (nom d'hôte).
- Il se présente sous son vrai nom, `AIONCrawler/0.1`.
- Il ne résout aucun CAPTCHA et ne se connecte à aucun compte.
- Il ne change ni d'adresse IP, ni de cookies, ni d'empreinte pour passer un blocage.
- Si un site refuse l'accès, tout l'hôte reste refusé, 7 jours par défaut.
- LinkedIn, Instagram, TikTok, Facebook, Messenger, X et Threads passent seulement par l'API Apify, avec ton propre jeton.

Tu restes responsable de ton usage : conditions des sites, droit d'auteur, données personnelles (RGPD).

## Activer la recherche

`search` a besoin d'[Agent-Reach](https://github.com/Panniantong/agent-reach) 1.6 ou plus récent. Il utilise le moteur Exa, sans compte. Ta requête part chez Exa.
Si Agent-Reach est installé ailleurs, donne le chemin de son Python dans la variable `AION_AGENT_REACH_PYTHON`.

Voies en option, avec une clé dans une variable d'environnement : `FIRECRAWL_API_KEY` et `APIFY_TOKEN`. Ne les écris jamais dans un fichier du projet.

## Questions fréquentes

**Comment extraire le texte d'une page web pour une IA ?**
Lance `python -m aion_crawler fetch <url>`. Tu obtiens le titre, l'adresse et le texte principal. Les tableaux et le gras ne sont pas gardés.

**Comment parcourir un site en respectant robots.txt ?**
Lance `python -m aion_crawler crawl <url> --max-pages 20`. Les règles de robots.txt sont vérifiées avant chaque page.

**Comment lister toutes les pages d'un site ?**
Lance `python -m aion_crawler sitemap <url> --max-items 1000`. L'outil lit 10 plans de site au plus et dit si la liste est incomplète.

**Peut-il passer Cloudflare ou un CAPTCHA ?**
Non. Une page de vérification est un refus.

**Lit-il les pages en JavaScript ?**
Non. Il lit le HTML envoyé par le serveur.

## Ce qui est testé et ce qui ne l'est pas

- Testé : Windows 11 avec Python 3.12, 115 tests hors réseau, et quelques vraies pages publiques.
- Testé par GitHub Actions à chaque changement : les tests hors réseau, sous Linux, macOS et Windows, avec Python 3.10 et 3.12. Aucun vrai appel web n'a encore été fait sous Linux ni macOS.
- Jamais testé : les vrais services Firecrawl et Apify. Leurs voies sont testées avec des réponses simulées.

## Limites connues

- Le cache n'expire pas. Efface `storage/cache/` pour relire une page.
- Une réponse de plus de 10 Mo est arrêtée. Ce plafond se règle dans `config.toml`, de 1 à 100 Mo.
- Une adresse privée est refusée, mais un nom public qui pointe vers une adresse privée n'est pas détecté. N'offre pas cet outil comme service à des inconnus.
- Si robots.txt redirige vers un autre nom d'hôte, la réponse est un refus. Donne l'adresse finale, par exemple avec `www.`.

## Auteur

Créé par **Sam AION**.

- TikTok : https://www.tiktok.com/@sam.aion
- Instagram : https://www.instagram.com/sam.aionn/

## Licence

[Apache-2.0](LICENSE). Garde le fichier [`NOTICE`](NOTICE) si tu redistribues l'outil. Le nom AION et le logo de [`docs/logo.svg`](docs/logo.svg) ne sont pas couverts par cette licence.
