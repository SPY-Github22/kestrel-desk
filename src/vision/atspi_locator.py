"""CPU-only AT-SPI2 Accessibility Tree Target Finder for Mini Alexa.

Complements KWin window geometry (Tier 1) and Tesseract OCR (Tier 3) by querying
live Linux Accessibility (`org.a11y.Bus` via `gi.repository.Atspi`) for semantic
UI widgets: buttons, tabs, menu items, text fields, checkboxes, and unlabeled
icon buttons that expose accessible names or descriptions.
"""

from __future__ import annotations

import difflib
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_INTERACTIVE_ROLES = frozenset({
    "button",
    "push button",
    "push button menu",
    "toggle button",
    "menu button",
    "menu item",
    "check menu item",
    "radio menu item",
    "page tab",
    "text",
    "entry",
    "password text",
    "search",
    "check box",
    "radio button",
    "combo box",
    "link",
    "spin button",
    "slider",
    "menu",
})

_ROLE_HINT_PATTERNS: Tuple[Tuple[re.Pattern[str], frozenset[str]], ...] = (
    (re.compile(r"\b(?:button|btn|icon)\b", re.I), frozenset({"button", "push button", "push button menu", "toggle button", "menu button"})),
    (re.compile(r"\btab\b", re.I), frozenset({"page tab"})),
    (re.compile(r"\bmenu\b", re.I), frozenset({"menu item", "menu", "check menu item", "radio menu item"})),
    (re.compile(r"\b(?:input|box|field|search|address|bar)\b", re.I), frozenset({"text", "entry", "combo box", "search"})),
    (re.compile(r"\b(?:check|checkbox|toggle|switch)\b", re.I), frozenset({"check box", "toggle button", "check menu item"})),
    (re.compile(r"\blink\b", re.I), frozenset({"link"})),
)

_SKIP_DAEMON_APPS = frozenset({
    "xembedsniproxy",
    "gmenudbusmenuproxy",
    "kaccess",
    "xdg-desktop-portal-gtk",
    "xdg-desktop-portal-kde",
})


@dataclass
class AtspiNodeBox:
    """Resolved accessible UI widget with screen-space bounding box."""

    name: str
    description: str
    role: str
    x: int
    y: int
    width: int
    height: int
    showing: bool = True
    enabled: bool = True
    app_name: str = ""
    url: str = ""

    @property
    def cx(self) -> int:
        return self.x + self.width // 2

    @property
    def cy(self) -> int:
        return self.y + self.height // 2

    @property
    def label(self) -> str:
        return (self.name or self.description or self.role or "element").strip()


def extract_role_hint(query_hint: str) -> Optional[frozenset[str]]:
    """Infer preferred AT-SPI role set from phrasing like 'settings icon' or 'search bar'."""
    if not query_hint:
        return None
    for pat, roles in _ROLE_HINT_PATTERNS:
        if pat.search(query_hint):
            return roles
    return None


def _norm_text(text: str) -> str:
    return re.sub(r"[^\w\s]+", " ", (text or "").lower()).strip()


def score_atspi_candidate(
    query_phrase: str,
    node: AtspiNodeBox,
    preferred_roles: Optional[frozenset[str]] = None,
) -> float:
    """Score how well an accessible widget matches `query_phrase` (0.0 = reject)."""
    if not node.showing or not node.enabled:
        return 0.0
    if node.width < 4 or node.height < 4:
        return 0.0
    # Reject giant container panes unless explicitly interactive and reasonably sized
    if node.width > 1200 and node.height > 750 and node.role not in _INTERACTIVE_ROLES:
        return 0.0

    q_norm = _norm_text(query_phrase)
    if not q_norm:
        return 0.0
    q_tokens = q_norm.split()
    compact_q = "".join(q_tokens)

    best_text_score = 0.0
    for raw_field, weight in ((node.name, 1.0), (node.description, 0.92)):
        cand_norm = _norm_text(raw_field)
        if not cand_norm:
            continue
        compact_c = cand_norm.replace(" ", "")

        if cand_norm == q_norm or compact_c == compact_q:
            ratio = 1.0
        elif len(q_norm) < 4:
            # Guard short queries ("ok", "go") against substring false positives like "Look"
            cand_words = cand_norm.split()
            ratio = 0.92 if q_norm in cand_words else difflib.SequenceMatcher(None, compact_q, compact_c).ratio()
            if ratio < 0.85:
                ratio = 0.0
        elif q_norm in cand_norm or compact_q in compact_c:
            # Penalize very long paragraphs/descriptions weakly matching a short label
            len_ratio = min(1.0, len(compact_q) / max(1, len(compact_c)))
            ratio = 0.82 + 0.14 * len_ratio
        else:
            ratio = difflib.SequenceMatcher(None, q_norm, cand_norm).ratio()

        if ratio >= 0.78:
            best_text_score = max(best_text_score, ratio * 100.0 * weight)

    if best_text_score <= 0.0:
        return 0.0

    role_lower = node.role.lower()
    role_bonus = 0.0
    if preferred_roles and role_lower in preferred_roles:
        role_bonus += 18.0
    elif role_lower in _INTERACTIVE_ROLES:
        role_bonus += 8.0
    elif role_lower in ("label", "static", "panel", "filler"):
        role_bonus -= 6.0

    # Slightly prefer compact control widgets over oversized wrapper frames
    area = node.width * node.height
    area_penalty = 6.0 if area > 400_000 else 0.0

    return best_text_score + role_bonus - area_penalty


def select_best_atspi_node(
    query_phrase: str,
    nodes: Sequence[AtspiNodeBox],
    window_bounds: Optional[Tuple[int, int, int, int]] = None,
    query_hint: str = "",
) -> Optional[AtspiNodeBox]:
    """Choose the highest-scoring visible accessible widget within optional window bounds."""
    if not query_phrase or not nodes:
        return None

    preferred_roles = extract_role_hint(query_hint or query_phrase)
    best_node: Optional[AtspiNodeBox] = None
    best_score = 0.0

    for node in nodes:
        if window_bounds is not None:
            wx, wy, ww, wh = window_bounds
            if ww > 40 and wh > 40:
                # Require center within window bounds (+24px CSD/shadow tolerance)
                if not (wx - 24 <= node.cx <= wx + ww + 24 and wy - 24 <= node.cy <= wy + wh + 24):
                    continue

        score = score_atspi_candidate(query_phrase, node, preferred_roles=preferred_roles)
        if score > best_score:
            best_score = score
            best_node = node

    return best_node


class AtspiTargetFinder:
    """Traverses live KDE/GTK/Qt/Browser AT-SPI2 trees under strict node & time budgets."""

    def __init__(
        self,
        max_depth: int = 18,
        max_nodes: int = 1500,
        time_budget_sec: float = 0.18,
        auto_enable_bus: bool = True,
        node_collector: Optional[Callable[[Sequence[str]], List[AtspiNodeBox]]] = None,
    ) -> None:
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.time_budget_sec = time_budget_sec
        self.auto_enable_bus = auto_enable_bus
        self._node_collector = node_collector
        self._bus_checked = False

    def ensure_a11y_enabled(self) -> bool:
        """Enable `org.a11y.Status.IsEnabled` on session D-Bus without launching Orca."""
        if self._bus_checked:
            return True
        self._bus_checked = True
        if not self.auto_enable_bus:
            return False
        if shutil.which("gdbus"):
            try:
                proc = subprocess.run(
                    [
                        "gdbus",
                        "call",
                        "--session",
                        "--dest",
                        "org.a11y.Bus",
                        "--object-path",
                        "/org/a11y/bus",
                        "--method",
                        "org.freedesktop.DBus.Properties.Set",
                        "org.a11y.Status",
                        "IsEnabled",
                        "<true>",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                    check=False,
                )
                return proc.returncode == 0
            except Exception as exc:
                logger.debug("Could not enable AT-SPI2 bus flag via gdbus: %s", exc)
        return False

    def find_target(
        self,
        label_query: str,
        app_names: Sequence[str] = (),
        window_bounds: Optional[Tuple[int, int, int, int]] = None,
        query_hint: str = "",
    ) -> Optional[AtspiNodeBox]:
        """Find best matching accessible widget for `label_query`."""
        if not label_query:
            return None

        if self._node_collector is not None:
            nodes = self._node_collector(app_names)
        else:
            self.ensure_a11y_enabled()
            nodes = self._collect_live_nodes(app_names)

        return select_best_atspi_node(
            label_query,
            nodes,
            window_bounds=window_bounds,
            query_hint=query_hint,
        )

    def _collect_live_nodes(self, app_names: Sequence[str], *, include_link_urls: bool = False) -> List[AtspiNodeBox]:
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
        except Exception as exc:
            logger.debug("gi.repository.Atspi unavailable: %s", exc)
            return []

        try:
            desktop = Atspi.get_desktop(0)
            app_count = desktop.get_child_count()
        except Exception as exc:
            logger.debug("Failed to read AT-SPI desktop: %s", exc)
            return []

        wanted = [a.lower().strip() for a in app_names if a and a.strip()]
        target_apps: List[Tuple[str, Any]] = []
        fallback_apps: List[Tuple[str, Any]] = []

        for idx in range(app_count):
            try:
                app_acc = desktop.get_child_at_index(idx)
                if app_acc is None:
                    continue
                aname = (app_acc.get_name() or "").strip()
                aname_low = aname.lower()
                if not aname_low or aname_low in _SKIP_DAEMON_APPS:
                    continue
                if wanted and any(w in aname_low or aname_low in w for w in wanted):
                    target_apps.append((aname, app_acc))
                else:
                    fallback_apps.append((aname, app_acc))
            except Exception:
                continue

        roots = target_apps if target_apps else fallback_apps
        if not roots:
            return []

        nodes: List[AtspiNodeBox] = []
        deadline = time.monotonic() + self.time_budget_sec
        visited = 0

        for app_name, root in roots:
            stack: List[Tuple[Any, int]] = [(root, 0)]
            while stack:
                if visited >= self.max_nodes or time.monotonic() > deadline:
                    break
                acc, depth = stack.pop()
                if acc is None or depth > self.max_depth:
                    continue
                visited += 1

                try:
                    state_set = acc.get_state_set()
                    showing = bool(state_set and state_set.contains(Atspi.StateType.SHOWING))
                    visible = bool(state_set and state_set.contains(Atspi.StateType.VISIBLE))
                    enabled = bool(state_set and state_set.contains(Atspi.StateType.ENABLED))
                    if not (showing or visible):
                        continue

                    role_name = (acc.get_role_name() or "").strip().lower()
                    name = (acc.get_name() or "").strip()
                    desc = (acc.get_description() or "").strip()

                    if showing and (name or desc):
                        comp = acc.get_component_iface()
                        if comp is not None:
                            rect = comp.get_extents(Atspi.CoordType.SCREEN)
                            if rect.width >= 4 and rect.height >= 4 and rect.x > -4000 and rect.y > -4000:
                                url = ""
                                if include_link_urls and role_name == "link":
                                    try:
                                        hyperlink = acc.get_hyperlink()
                                        url = (hyperlink.get_uri(0) or "") if hyperlink else ""
                                    except Exception:
                                        pass
                                nodes.append(
                                    AtspiNodeBox(
                                        name=name,
                                        description=desc,
                                        role=role_name,
                                        x=int(rect.x),
                                        y=int(rect.y),
                                        width=int(rect.width),
                                        height=int(rect.height),
                                        showing=showing,
                                        enabled=enabled,
                                        app_name=app_name,
                                        url=url,
                                    )
                                )

                    child_count = min(120, acc.get_child_count())
                    for c_idx in range(child_count - 1, -1, -1):
                        child = acc.get_child_at_index(c_idx)
                        if child is not None:
                            stack.append((child, depth + 1))
                except Exception:
                    continue

        return nodes
