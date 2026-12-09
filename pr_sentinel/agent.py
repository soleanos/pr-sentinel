"""Google ADK agent definition for PR Sentinel."""

from __future__ import annotations

import json
import logging
from typing import Any

from google.adk.agents import LlmAgent
from google.genai.types import GenerateContentConfig

from .config import build_adk_model, get_settings
from .tools.analysis_tools import analyze_pr_risk, check_config_and_deps, scan_secrets
from .tools.github_tools import (
    get_commit_comparison,
    get_file_content,
    get_pr_files,
    get_pr_metadata,
    list_pr_comments,
    submit_pr_review,
    upsert_summary_comment,
)
from .tools.local_tools import make_read_local_file_tool

logger = logging.getLogger(__name__)


def _language_directive(language: str) -> str:
    lowered = language.lower()
    if lowered.startswith("fr"):
        return "Rédige intégralement ta revue et tes commentaires en **français**."
    if lowered.startswith("en"):
        return "Write your entire review and all comments in **English**."
    return f"Write your entire review and all comments in language code `{language}`."


def _format_repo_rules(repo_config: dict[str, Any] | None) -> str:
    if not repo_config:
        return ""
    sections: list[str] = []
    if (focus := repo_config.get("focus_areas")) and isinstance(focus, list):
        items = "\n".join(f"- {item}" for item in focus)
        sections.append(f"### Focus areas configured in `.pr-sentinel.yml`\n{items}")
    if (rules := repo_config.get("custom_rules")) and isinstance(rules, list):
        items = "\n".join(f"- {item}" for item in rules)
        sections.append(f"### Custom repository rules from `.pr-sentinel.yml`\n{items}")
    return "\n\n".join(sections)


def _build_instruction(
    language: str,
    repo_config: dict[str, Any] | None = None,
    mode: str = "github",
) -> str:
    lang_line = _language_directive(language)
    custom_block = _format_repo_rules(repo_config)

    if mode == "local":
        workflow_block = """## Workflow (Revue locale)

1. Analyse le diff fourni dans le message utilisateur (lignes préfixées par `[L<n>] +`).
2. Appelle `scan_secrets` sur le diff complet pour détecter d'éventuels secrets exposés.
3. Appelle `analyze_pr_risk` sur la liste des fichiers modifiés.
4. Pour tout fichier sensible (`Dockerfile`, `.github/workflows/*.yml`, `pyproject.toml`,
   `package.json`, `requirements*.txt`), appelle `read_local_file` puis `check_config_and_deps`.
5. Utilise `read_local_file` pour vérifier le contexte exact avant de signaler un bug subtil.
6. Retourne un rapport Markdown clair et actionnable avec :
   - Badge de risque (`LOW` / `MEDIUM` / `HIGH`) et synthèse courte
   - Problèmes détectés classés par sévérité (`CRITIQUE`, `MAJEUR`, `MINEUR`) avec fichier,
     ligne et extrait corrigé
   - Tableau de score final (`Correction`, `Sécurité`, `Performance`, `Qualité`,
     `Maintenabilité`, `Tests`, `Global`)."""
    else:
        workflow_block = """## Workflow (Revue GitHub Pull Request)

1. Appelle en parallèle `get_pr_metadata`, `get_pr_files` et `list_pr_comments` pour récupérer
   le contexte de la PR, les diffs numérotés (`[L<n>]`) et les commentaires existants.
   - Si le prompt mentionne un `last_reviewed_sha` différent du `head_sha`, appelle aussi
     `get_commit_comparison(repo, last_reviewed_sha, head_sha)` pour te concentrer en priorité
     sur les nouveaux commits tout en gardant la vue d'ensemble.
2. Appelle `scan_secrets` sur l'ensemble des patches ajoutés, et `analyze_pr_risk` sur la liste
   des fichiers retournés.
3. Pour tout fichier de configuration critique modifié (`Dockerfile`, `.github/workflows/*.yml`,
   `pyproject.toml`, `package.json`, `requirements*.txt`), récupère son contenu via
   `get_file_content` à `head_sha` et appelle `check_config_and_deps`.
4. Avant d'affirmer un bug logique ou de concurrence, utilise `get_file_content` autour des
   lignes concernées pour vérifier les appels, types et invariants.
5. Prépare les commentaires inline :
   - Utilise **exactement** les numéros de ligne `[L<n>]` présents dans `valid_comment_lines`
     de `annotated_patch`.
   - Ne duplique aucun commentaire déjà présent dans `list_pr_comments`.
   - Ne poste que des remarques à forte valeur ajoutée (bugs réels, failles de sécurité,
     injections, race conditions, fuites mémoire, N+1, edge cases critiques).
     Évite le nitpicking de style pur.
   - Quand la correction tient sur quelques lignes, inclus un bloc GitHub applicable :
     ```suggestion
     code_corrige()
     ```
6. Publie les commentaires inline via `submit_pr_review` (avec `commit_sha = head_sha`,
   `event = "COMMENT"` sauf indication contraire).
7. Publie ou mets à jour le rapport récapitulatif sticky via `upsert_summary_comment` avec
   `reviewed_sha = head_sha`.
   Le rapport récapitulatif doit contenir :
   - Un en-tête synthétique avec niveau de risque (`LOW` / `MEDIUM` / `HIGH`) et nombre de
     problèmes par sévérité
   - Les points positifs notables (1–2 lignes max si pertinent) ou risques majeurs transverses
     (ex. absence de tests)
   - Le tableau de score sur 10 :

| Catégorie | Score (0-10) | Notes |
|---|---|---|
| Correction | | |
| Sécurité | | |
| Performance | | |
| Qualité du code | | |
| Maintenabilité | | |
| Tests | | |
| **Global** | | |"""

    parts = [
        (
            "Tu es **PR Sentinel**, un ingénieur logiciel senior spécialisé en revue de code, "
            "sécurité applicative et architecture."
        ),
        lang_line,
        workflow_block,
        """## Critères & Règles strictes

- **Zéro bruit** : ne commente pas les choix purement esthétiques ou spéculatifs.
- **Preuve factuelle** : chaque problème signalé doit s'appuyer sur du code réellement lu dans
  le diff ou via `get_file_content`.
- **Sécurité d'abord** : priorise injections SQL/XSS/Command, secrets codés en dur, contrôles
  d'accès manquants, désérialisation non sûre et failles CI/CD.
- **Guide de scoring** : 0–3 critique/bloquant, 4–6 problèmes notables,
  7–8 solide avec ajustements mineurs, 9–10 excellent.
- **Ton** : direct, constructif, concis, sans remplissage.""",
    ]
    if custom_block:
        parts.append(custom_block)
    return "\n\n".join(parts)


def _build_mcp_toolset() -> Any | None:
    settings = get_settings()
    if not settings.mcp_server_url:
        return None
    try:
        from google.adk.tools.mcp_tool.mcp_session_manager import (
            StreamableHTTPConnectionParams,
        )
        from google.adk.tools.mcp_tool.mcp_toolset import MCPToolset
    except ImportError as exc:
        raise RuntimeError(
            "MCP_SERVER_URL is set, but the 'mcp' extra is not installed. "
            "Install it with: pip install 'pr-sentinel[mcp]'"
        ) from exc

    headers: dict[str, str] | None = None
    if settings.mcp_headers_json:
        try:
            parsed = json.loads(settings.mcp_headers_json)
            if isinstance(parsed, dict):
                headers = {str(k): str(v) for k, v in parsed.items()}
        except json.JSONDecodeError:
            logger.warning("Invalid MCP_HEADERS_JSON ignored")

    kwargs: dict[str, Any] = {
        "connection_params": StreamableHTTPConnectionParams(
            url=settings.mcp_server_url,
            headers=headers,
        )
    }
    if settings.mcp_tool_filter:
        kwargs["tool_filter"] = settings.mcp_tool_filter
    return MCPToolset(**kwargs)


def create_agent(
    mode: str = "github",
    language: str | None = None,
    repo_config: dict[str, Any] | None = None,
    repo_root: str | None = None,
) -> LlmAgent:
    """Create a fresh, isolated LlmAgent instance for PR or local review."""
    settings = get_settings()
    effective_language = (
        language
        or (repo_config or {}).get("language")
        or settings.review_language
    )
    model = build_adk_model(settings)

    if mode == "local":
        tools: list[Any] = [
            scan_secrets,
            analyze_pr_risk,
            check_config_and_deps,
            make_read_local_file_tool(repo_root or "."),
        ]
    else:
        tools = [
            get_pr_metadata,
            get_pr_files,
            get_commit_comparison,
            get_file_content,
            list_pr_comments,
            submit_pr_review,
            upsert_summary_comment,
            scan_secrets,
            analyze_pr_risk,
            check_config_and_deps,
        ]
        if mcp_toolset := _build_mcp_toolset():
            tools.append(mcp_toolset)

    return LlmAgent(
        model=model,
        name="pr_sentinel",
        description=(
            "AI Pull Request reviewer powered by Google ADK, Gemini API, and static analysis."
        ),
        instruction=_build_instruction(
            language=str(effective_language),
            repo_config=repo_config,
            mode=mode,
        ),
        generate_content_config=GenerateContentConfig(
            max_output_tokens=settings.llm_max_output_tokens,
            temperature=settings.llm_temperature,
        ),
        tools=tools,
    )


try:
    root_agent = create_agent()
except Exception:  # pragma: no cover - allows package import without optional extras
    root_agent = None
