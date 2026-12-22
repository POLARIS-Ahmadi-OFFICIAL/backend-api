"""Static integrity checks for the LiteratureAgent controller and the programs it embeds.

The controller ships most of its logic as Python source inside string constants
(written to disk and run at runtime), so ordinary linting never sees it. These
tests parse those strings and check them like normal code.
"""
from __future__ import annotations

import ast
import builtins
import re
import symtable
from pathlib import Path

import pytest

CONTROLLER = (
    Path(__file__).resolve().parents[1]
    / "literature_agent" / "controller" / "literature_agent_full_end_to_end_v21_3_english_sanitizer.py"
)


def _embedded_sources() -> dict[str, str]:
    tree = ast.parse(CONTROLLER.read_text(encoding="utf-8"))
    return {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and len(node.value.value) > 10_000
    }


def _module_level_names(tree: ast.Module) -> set[str]:
    """Names bound at module level, including inside top-level try/if/with blocks."""
    names = set(dir(builtins)) | {"__file__", "__name__"}

    def bind(target: ast.AST) -> None:
        for node in ast.walk(target):
            if isinstance(node, ast.Name):
                names.add(node.id)

    def visit(statements: list[ast.stmt]) -> None:
        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    names.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    bind(target)
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                bind(node.target)
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                bind(node.target)
            elif isinstance(node, ast.With):
                for item in node.items:
                    if item.optional_vars is not None:
                        bind(item.optional_vars)
            for field in ("body", "orelse", "finalbody"):
                visit(getattr(node, field, []) or [])
            for handler in getattr(node, "handlers", []) or []:
                if handler.name:
                    names.add(handler.name)
                visit(handler.body)

    visit(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            names.update(node.names)
    return names


def _undefined_globals_in_live_functions(source: str) -> list[str]:
    """Undefined globals referenced by the last (live) definition of each top-level function."""
    tree = ast.parse(source)
    defined = _module_level_names(tree)
    live = {
        node.name: node.lineno
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    problems = []

    def walk(table: symtable.SymbolTable, owner: str) -> None:
        for symbol in table.get_symbols():
            if symbol.is_global() and symbol.is_referenced() and symbol.get_name() not in defined:
                problems.append(f"{owner} -> {symbol.get_name()}")
        for child in table.get_children():
            walk(child, owner)

    for child in symtable.symtable(source, "embedded", "exec").get_children():
        if child.get_type() == "function" and live.get(child.get_name()) == child.get_lineno():
            walk(child, f"{child.get_name()}:{child.get_lineno()}")
    return problems


SOURCES = _embedded_sources()


def test_controller_embeds_expected_programs():
    assert {"_LITERATURE_AGENT_SOURCE", "_INTEGRATION_BRIDGE_SOURCE"} <= SOURCES.keys()


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_embedded_program_compiles(name):
    compile(SOURCES[name], name, "exec")


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_embedded_program_has_no_control_characters(name):
    # A "\b" written without escaping becomes a backspace, silently breaking regexes.
    bad = sorted({hex(ord(ch)) for ch in SOURCES[name] if ord(ch) < 32 and ch not in "\n\t\r"})
    assert bad == []


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_live_functions_reference_only_defined_globals(name):
    assert _undefined_globals_in_live_functions(SOURCES[name]) == []


def test_controller_live_functions_reference_only_defined_globals():
    assert _undefined_globals_in_live_functions(CONTROLLER.read_text(encoding="utf-8")) == []


def test_section_boost_patterns_match_section_words():
    source = SOURCES["_LITERATURE_AGENT_SOURCE"]
    patterns = re.findall(r're\.search\(r"(\\b\([^"]+\)\\b)", chunk_low\)', source)
    assert len(patterns) == 5
    assert re.search(patterns[0], "device fabrication and experimental methods")


def test_checker_detects_undefined_global():
    sample = "X = 1\ndef f():\n    return X + missing\n"
    assert _undefined_globals_in_live_functions(sample) == ["f:2 -> missing"]
