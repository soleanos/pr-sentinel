# PR Sentinel

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![Google ADK](https://img.shields.io/badge/Google%20ADK-Agent-4285F4.svg)](https://google.github.io/adk-docs/)
[![Gemini API](https://img.shields.io/badge/Gemini%20API-Ready-8E75B2.svg)](https://ai.google.dev/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**PR Sentinel** est un agent de revue de code autonome basé sur **Google ADK** et l'**API Gemini** (extensible à tout LLM via LiteLLM et aux serveurs MCP).
Il analyse vos Pull Requests GitHub (ou vos diffs Git locaux), détecte les failles de sécurité, secrets exposés, bugs logiques et risques d'architecture, puis publie des **commentaires inline avec suggestions applicables** ainsi qu'un **rapport récapitulatif sticky** mis à jour à chaque push.

---

## Fonctionnalités clés

- **Revue GitHub native clé en main** : GitHub Action composite (`action.yml`) prête à l'emploi en 10 lignes de YAML.
- **Propulsé par Gemini API par défaut** : fonctionne immédiatement avec votre `GEMINI_API_KEY` (`gemini-2.5-flash` ou `gemini-2.5-pro`), et reste compatible multi-LLM via LiteLLM (OpenAI, Anthropic, Ollama, OpenRouter).
- **Commentaires inline précis & suggestions GitHub** : numérotation automatique des lignes de diff (`[L<n>]`), vérification du contexte fichier avant d'affirmer un bug, blocs ```` ```suggestion ```` applicables en 1 clic, et repli automatique en cas d'erreur HTTP 422.
- **Revue incrémentale & commentaire sticky** : mémorise le dernier commit analysé (`<!-- pr-sentinel-sha:... -->`) pour ne pas répéter les mêmes remarques ni gaspiller de tokens si rien n'a changé.
- **Outils d'analyse statique intégrés** :
  - `scan_secrets` : détection de clés API, tokens, clés privées PEM, URI BDD avec mot de passe, variables sensibles à forte entropie (avec masquage systématique).
  - `analyze_pr_risk` : calcul du niveau de risque (`LOW` / `MEDIUM` / `HIGH`), fichiers sensibles touchés, absence de tests, heuristiques de failles (`eval`, `shell=True`, SQL f-strings, `verify=False`, etc.).
  - `check_config_and_deps` : audit des `Dockerfile`, workflows `.github/workflows/*.yml`, `pyproject.toml` et `package.json`.
- **Configuration par dépôt (`.pr-sentinel.yml`)** : personnalisez la langue, les patterns à ignorer, les zones de focus et vos règles métier.
- **3 modes d'exécution** : GitHub Action, CLI locale (`pr-sentinel local`), ou serveur Webhook FastAPI (`pr-sentinel webhook`) avec vérification HMAC-SHA256 et commande `/review` en commentaire de PR.
- **Extensible via MCP** : connectez optionnellement un serveur MCP externe (`MCP_SERVER_URL`) pour ajouter des outils métier (SonarQube, Jira, Snyk, etc.).

---

## Architecture

```mermaid
flowchart LR
    Trigger["GitHub PR / CLI / Webhook"] --> Runner["Runner PR Sentinel"]
    Runner --> Agent["Agent Google ADK (Gemini API / LiteLLM)"]
    Agent --> GH["Outils GitHub REST"]
    Agent --> Static["Analyse Statique & Secrets"]
    Agent --> MCP["Serveur MCP (Optionnel)"]
    GH --> Output["Commentaires Inline + Rapport Sticky"]
```

---

## Démarrage rapide 1 : GitHub Actions + Gemini API (Recommandé)

### 1. Ajouter votre clé API Gemini aux secrets du dépôt

Dans votre dépôt cible sur GitHub :
`Settings` → `Secrets and variables` → `Actions` → `New repository secret` → **`GEMINI_API_KEY`**.

### 2. Créer `.github/workflows/code-review.yml` dans votre dépôt

```yaml
name: AI Code Review

on:
  pull_request:
    types: [opened, synchronize, reopened]
  issue_comment:
    types: [created]

permissions:
  contents: read
  pull-requests: write
  issues: write

jobs:
  pr-sentinel:
    if: >
      github.event_name == 'pull_request' ||
      (github.event_name == 'issue_comment' &&
       github.event.issue.pull_request != null &&
       contains(github.event.comment.body, '/review'))
    runs-on: ubuntu-latest
    steps:
      - name: Run PR Sentinel
        uses: <VOTRE_COMPTE_GITHUB>/pr-sentinel@main
        with:
          gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          model: gemini-2.5-flash
          language: fr
```

> Remplacez `<VOTRE_COMPTE_GITHUB>` par votre nom d'utilisateur ou organisation GitHub hébergeant `pr-sentinel`.
> Astuce : utilisez le projet compagnon **`pr-sentinel-demo`** pour tester immédiatement ce workflow sur une vraie Pull Request !

---

## Démarrage rapide 2 : CLI & Revue locale

### Installation

```bash
git clone https://github.com/<VOTRE_COMPTE_GITHUB>/pr-sentinel.git
cd pr-sentinel
python -m venv .venv
# Linux / macOS : source .venv/bin/activate
# Windows PowerShell : .\.venv\Scripts\Activate.ps1

pip install -e .
# Pour d'autres LLM via LiteLLM ou un serveur MCP :
# pip install -e ".[all]"
```

### Exemples d'utilisation

```bash
# Configurer vos clés dans .env (voir .env.example)
cp .env.example .env

# 1. Analyser une Pull Request GitHub (avec simulation --dry-run possible)
pr-sentinel review owner/repo 42 --dry-run --output review_42.md

# 2. Analyser vos modifications locales non commitées avant de pousser
pr-sentinel local

# 3. Analyser uniquement les fichiers stagés ou par rapport à main
pr-sentinel local --staged
pr-sentinel local --base main --output local_review.md
```

---

## Démarrage rapide 3 : Serveur Webhook & Docker

Idéal si vous souhaitez héberger PR Sentinel sur votre propre serveur (Cloud Run, Fly.io, VPS, Kubernetes) :

```bash
# En local
pr-sentinel webhook --port 8000

# Avec Docker
docker build -t pr-sentinel .
docker run --rm -p 8000:8000 --env-file .env pr-sentinel
```

Endpoints exposés :
- `GET /health` — sonde de disponibilité (`{"status": "ok"}`)
- `POST /webhook/github` — reçoit les événements `pull_request` et `issue_comment` (`/review`), vérifiés via l'en-tête HMAC-SHA256 `X-Hub-Signature-256`.

---

## Outils intégrés à l'agent

| Outil | Rôle |
|---|---|
| `get_pr_metadata` | Récupère titre, auteur, branches, SHA `base`/`head`, état draft et statistiques |
| `get_pr_files` | Récupère les fichiers modifiés, ignore les lockfiles/assets et numérote chaque ligne (`[L<n>]`) |
| `get_commit_comparison` | Compare `last_reviewed_sha...head_sha` lors d'une revue incrémentale |
| `get_file_content` | Lit un extrait exact d'un fichier à `head_sha` pour vérifier le contexte |
| `list_pr_comments` | Liste les commentaires existants pour éviter tout doublon |
| `submit_pr_review` | Poste la revue avec commentaires inline et blocs `suggestion` (fallback auto sur 422) |
| `upsert_summary_comment` | Crée ou met à jour le commentaire récapitulatif sticky |
| `scan_secrets` | Détecte clés API, tokens, clés privées, URI BDD et chaînes à forte entropie |
| `analyze_pr_risk` | Évalue le niveau de risque, les chemins sensibles, l'absence de tests et les code smells |
| `check_config_and_deps` | Audite `Dockerfile`, `.github/workflows/*.yml`, `pyproject.toml` et `package.json` |

---

## Configuration par dépôt (`.pr-sentinel.yml`)

Ajoutez un fichier `.pr-sentinel.yml` à la racine du dépôt analysé pour adapter les revues :

```yaml
language: fr
ignore_patterns:
  - "migrations/**"
  - "docs/generated/**"
focus_areas:
  - "Sécurité des endpoints FastAPI et validation des entrées"
  - "Gestion propre des transactions SQLite et fermeture des ressources"
custom_rules:
  - "Toute nouvelle route API doit disposer d'au moins un test automatisé"
  - "Aucune requête SQL ne doit être construite par interpolation de chaîne"
```

---

## Variables d'environnement

| Variable | Obligatoire | Défaut | Description |
|---|---|---|---|
| `GEMINI_API_KEY` | oui (Gemini) | — | Clé API Google Gemini (propagée automatiquement à ADK) |
| `LLM_MODEL` | non | `gemini-2.5-flash` | Modèle Gemini (`gemini-2.5-pro`) ou identifiant LiteLLM |
| `LLM_API_BASE` | non | — | URL d'un endpoint OpenAI-compatible / Ollama (active LiteLLM) |
| `LLM_API_KEY` | non | — | Clé API pour les fournisseurs LiteLLM |
| `LLM_TEMPERATURE` | non | `0.2` | Température de génération |
| `GITHUB_TOKEN` | oui (GitHub) | — | Token GitHub (`repo` / `pull-requests:write`) |
| `GITHUB_API_URL` | non | `https://api.github.com` | URL de l'API GitHub (utile pour GitHub Enterprise) |
| `GITHUB_WEBHOOK_SECRET` | non | — | Secret HMAC-SHA256 pour `/webhook/github` |
| `REVIEW_LANGUAGE` | non | `fr` | Langue des commentaires (`fr`, `en`, etc.) |
| `REVIEW_EVENT` | non | `COMMENT` | `COMMENT` (neutre) ou `AUTO` (`APPROVE`/`REQUEST_CHANGES`) |
| `MAX_INLINE_COMMENTS` | non | `15` | Nombre maximum de commentaires inline par revue |
| `REVIEW_DRAFTS` | non | `false` | Analyser ou non les PR en brouillon |
| `DRY_RUN` | non | `false` | Exécuter sans poster sur GitHub |
| `MCP_SERVER_URL` | non | — | URL HTTP Streamable d'un serveur MCP additionnel |

---

## Projet d'exemple compagnon (`pr-sentinel-demo`)

Le dossier voisin **`pr-sentinel-demo`** contient une API FastAPI prête à être poussée sur GitHub avec :
- Le workflow `.github/workflows/code-review.yml` déjà branché sur `pr-sentinel`
- Une branche `main` propre avec tests passants
- Une branche `demo/add-export-and-auth` prête pour ouvrir une Pull Request et voir **PR Sentinel** détecter et commenter automatiquement de vrais bugs (injection SQL, secret codé en dur, division par zéro, requête N+1, argument mutable).
