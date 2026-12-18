"""Discover challenges and expose metadata for the local judge API."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from .languages import LANGUAGES

DIFFICULTIES = ("easy", "medium", "hard")
_DIR_RE = re.compile(r"^(?P<number>\d+)_(?P<slug>.+)$")


def _class_literal_attributes(challenge_py: Path) -> dict[str, Any]:
    """Read literal class attributes without importing torch or executing submissions."""
    attributes: dict[str, Any] = {}
    try:
        tree = ast.parse(challenge_py.read_text(encoding="utf-8"), filename=str(challenge_py))
    except (OSError, SyntaxError):
        return attributes
    for node in tree.body:
        if not (isinstance(node, ast.ClassDef) and node.name == "Challenge"):
            continue
        for child in node.body:
            if isinstance(child, ast.Assign):
                targets = [target.id for target in child.targets if isinstance(target, ast.Name)]
                value_node = child.value
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                targets = [child.target.id]
                value_node = child.value
            else:
                continue
            for target in targets:
                try:
                    attributes[target] = ast.literal_eval(value_node)
                except (ValueError, TypeError, SyntaxError):
                    pass
        break
    return attributes


class ChallengeRegistry:
    def __init__(self, repo_root: Path, environment: dict[str, Any]):
        self.repo_root = repo_root
        self.challenges_dir = repo_root / "challenges"
        self.environment = environment
        self._challenges: dict[int, dict[str, Any]] = {}
        self._details: dict[int, dict[str, Any]] = {}
        self.refresh()

    def refresh(self) -> None:
        challenges: dict[int, dict[str, Any]] = {}
        for difficulty in DIFFICULTIES:
            difficulty_dir = self.challenges_dir / difficulty
            if not difficulty_dir.is_dir():
                continue
            for path in sorted(difficulty_dir.iterdir(), key=lambda p: p.name):
                if not path.is_dir() or not (path / "challenge.py").is_file():
                    continue
                match = _DIR_RE.match(path.name)
                if not match:
                    continue
                number = int(match.group("number"))
                meta = _class_literal_attributes(path / "challenge.py")
                title = meta.get("name") or match.group("slug").replace("_", " ").title()
                challenges[number] = {
                    "id": number,
                    "number": number,
                    "slug": match.group("slug"),
                    "name": str(title),
                    "difficulty": difficulty,
                    "path": f"{difficulty}/{path.name}",
                    "directory": str(path),
                    "atol": meta.get("atol"),
                    "rtol": meta.get("rtol"),
                    "num_gpus": meta.get("num_gpus"),
                    "access_tier": meta.get("access_tier"),
                }
        self._challenges = challenges
        self._details.clear()

    def list_challenges(self) -> list[dict[str, Any]]:
        order = {difficulty: index for index, difficulty in enumerate(DIFFICULTIES)}
        items = sorted(
            self._challenges.values(),
            key=lambda item: (order.get(item["difficulty"], 99), item["number"]),
        )
        public_fields = (
            "id",
            "number",
            "slug",
            "name",
            "difficulty",
            "path",
            "atol",
            "rtol",
            "num_gpus",
            "access_tier",
        )
        return [{key: item[key] for key in public_fields} for item in items]

    def _language_state(self, language: dict[str, Any], starter_text: str | None) -> tuple[bool, str | None]:
        if starter_text is None:
            return False, f"No starter template for {language['label']}"
        if not language["local_supported"]:
            return False, f"The local judge does not support {language['label']} yet"
        runtime = self.environment.get("languages", {}).get(language["id"], {})
        if not runtime.get("available"):
            reason = runtime.get("reason") or f"{language['label']} runtime is unavailable"
            return False, reason
        return True, None

    def get_challenge(self, challenge_id: int) -> dict[str, Any] | None:
        if challenge_id in self._details:
            return self._details[challenge_id]
        item = self._challenges.get(challenge_id)
        if item is None:
            return None
        directory = Path(item["directory"])
        description_path = directory / "challenge.html"
        description_html = (
            description_path.read_text(encoding="utf-8") if description_path.is_file() else ""
        )
        languages = []
        for language in LANGUAGES:
            starter_path = directory / "starter" / language["starter"]
            starter_text = None
            if starter_path.is_file():
                starter_text = starter_path.read_text(encoding="utf-8")
            available, reason = self._language_state(language, starter_text)
            languages.append(
                {
                    "id": language["id"],
                    "label": language["label"],
                    "extension": language["extension"],
                    "editor_mode": language["editor_mode"],
                    "local_supported": language["local_supported"],
                    "available": available,
                    "reason": reason,
                    "starter": starter_text,
                }
            )
        default_language = next((lang["id"] for lang in languages if lang["available"]), None)
        detail = {
            "id": item["id"],
            "number": item["number"],
            "slug": item["slug"],
            "name": item["name"],
            "difficulty": item["difficulty"],
            "path": item["path"],
            "atol": item["atol"],
            "rtol": item["rtol"],
            "num_gpus": item["num_gpus"],
            "access_tier": item["access_tier"],
            "description_html": description_html,
            "languages": languages,
            "default_language": default_language,
        }
        self._details[challenge_id] = detail
        return detail
