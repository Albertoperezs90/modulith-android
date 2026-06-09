"""Focused unit tests for ``analyzers.signature_index``.

These do not use any Gradle fixture — instead they write small Kotlin
sources to a temp directory shaped like ``<module>/src/main/kotlin/...``
and call ``build_graph`` directly. The goal is to lock in the lexical
scanner's contract for the six edge shapes the proposal commits to
(property, ctor param, fun param, fun return, supertype, type-argument)
plus the cross-module case and the documented out-of-scope limits.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modulith_android.analyzers import signature_index


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def _make_module(
    repo: Path,
    module_rel_path: str,
    package: str,
    *,
    sources: dict[str, str],
) -> None:
    base = repo / module_rel_path / "src" / "main" / "kotlin" / package.replace(".", "/")
    for filename, body in sources.items():
        _write(base / filename, f"package {package}\n\n{body}\n")


class SignatureIndexGraphTest(unittest.TestCase):
    def test_property_type_edge_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Holder.kt": (
                        "class Holder(val payload: Payload?)\n\nclass Payload(val x: Int)"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Payload", [])
        self.assertTrue(
            any(e.holder == "Holder" and e.member == "Holder.payload" for e in edges)
        )

    def test_constructor_parameter_edge_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={"Service.kt": "class Service(dep: Dependency)\n\nclass Dependency"},
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Dependency", [])
        self.assertTrue(any(e.holder == "Service" and e.member == "Service.dep" for e in edges))

    def test_function_parameter_and_return_edges_are_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Lib.kt": (
                        "fun convert(input: Input): Output = TODO()\n"
                        "\n"
                        "class Input\n"
                        "class Output\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        input_edges = graph.get("Input", [])
        output_edges = graph.get("Output", [])
        self.assertTrue(any(e.member == "convert.input" for e in input_edges))
        self.assertTrue(any(e.member == "convert#return" for e in output_edges))

    def test_supertype_edge_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Impl.kt": (
                        "class Impl : Service\n"
                        "\n"
                        "interface Service\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Service", [])
        # Supertype slot uses the holder's own simple name as the member.
        self.assertTrue(any(e.holder == "Impl" and e.member == "Impl" for e in edges))

    def test_type_argument_edge_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Box.kt": (
                        "class Box(val items: List<Payload>)\n"
                        "\n"
                        "class Payload\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Payload", [])
        self.assertTrue(any(e.holder == "Box" and e.member == "Box.items" for e in edges))

    def test_cross_module_edge_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={"Foo.kt": "data class Foo(val x: Int)"},
            )
            _make_module(
                repo,
                "moduleB",
                "com.example.b",
                sources={"Bar.kt": "import com.example.a.Foo\n\ndata class Bar(val foo: Foo)"},
            )
            graph = signature_index.build_graph(repo, (":moduleA", ":moduleB"))
        edges = graph.get("Foo", [])
        # The edge must be attributed to :moduleB (where the holder lives),
        # not :moduleA (where Foo is declared).
        matches = [
            e
            for e in edges
            if e.holder == "Bar" and e.module == ":moduleB" and e.member == "Bar.foo"
        ]
        self.assertTrue(matches)

    def test_builtin_types_are_filtered_out(self):
        """``Int``, ``String``, ``List`` and friends never appear as graph
        keys — flipping a stdlib type to internal is meaningless."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Trivial.kt": (
                        "class Trivial(val n: Int, val s: String, val xs: List<Int>)"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        self.assertNotIn("Int", graph)
        self.assertNotIn("String", graph)
        self.assertNotIn("List", graph)

    def test_inferred_member_getter_constructor_call_emits_inferred_edge(self):
        """A5 — ``class Holder { val payload get() = Payload(1) }``
        infers ``Payload`` as the property's ABI type. The edge is
        tagged ``inferred=True`` so downstream consumers can split it
        from explicit edges (e.g. for the visibility-audit lint).
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Holder.kt": (
                        "class Holder {\n"
                        "    val payload get() = Payload(1)\n"
                        "}\n"
                        "\n"
                        "class Payload(val x: Int)\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Payload", [])
        matches = [
            e for e in edges if e.holder == "Holder" and e.member == "Holder.payload"
        ]
        self.assertTrue(matches, "Expected an inferred edge from Payload → Holder.payload")
        self.assertTrue(
            all(e.inferred for e in matches),
            "Inferred-getter edges must carry inferred=True",
        )

    def test_explicit_typed_getter_does_not_double_emit_inferred_edge(self):
        """``val foo: Tracking get() = TrackingImpl(...)`` already
        contributes an explicit property-type edge (``Tracking``). A5
        must NOT additionally emit an inferred edge from
        ``TrackingImpl`` — the explicit annotation already pins the
        ABI, so the inferred path would be redundant noise.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Holder.kt": (
                        "class Holder {\n"
                        "    val payload: Tracking get() = TrackingImpl()\n"
                        "}\n"
                        "\n"
                        "interface Tracking\n"
                        "class TrackingImpl : Tracking\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        # TrackingImpl appears in the graph only via the supertype slot
        # on the class itself (Tracking ← TrackingImpl), NOT via
        # Holder.payload. An inferred edge would be a false positive.
        impl_edges = graph.get("TrackingImpl", [])
        self.assertFalse(
            any(e.member == "Holder.payload" for e in impl_edges),
            "Explicit-typed getter must not emit an inferred edge",
        )

    def test_lowercase_rhs_function_call_remains_uninferred(self):
        """Lexical floor that remains after A5 — when the RHS is a
        lowercase function call (``val foo get() = compute()``), we
        cannot resolve the return type without a Kotlin frontend, so no
        edge is added. The classifier will leave the candidate as
        ``internalize_candidate`` instead of ``blocked``; that's
        accepted by design and surfaced in the module docstring.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Holder.kt": (
                        "class Holder {\n"
                        "    val payload get() = compute()\n"
                        "}\n"
                        "\n"
                        "class Payload\n"
                        "fun compute(): Payload = Payload()\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        self.assertFalse(
            any(e.member == "Holder.payload" for e in graph.get("Payload", [])),
            "Lowercase-RHS function calls must stay outside the lexical floor",
        )

    def test_member_access_rhs_remains_uninferred(self):
        """Lexical floor — ``val foo get() = other.foo`` cannot be
        resolved lexically; the leading ``other`` is a lowercase
        identifier so no inferred edge is added. Documents the
        lowercase-leading-ident floor distinct from the function-call
        floor.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Holder.kt": (
                        "class Holder {\n"
                        "    val payload get() = other.value\n"
                        "}\n"
                        "\n"
                        "class Payload\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        self.assertNotIn("Payload", graph)

    def test_top_level_untyped_getter_emits_inferred_edge(self):
        """A5 also covers top-level ``val foo get() = Bar(...)``. The
        property's own simple name is the holder, since there is no
        enclosing class.
        """
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _make_module(
                repo,
                "moduleA",
                "com.example.a",
                sources={
                    "Lib.kt": (
                        "val payload get() = Payload(1)\n"
                        "\n"
                        "class Payload(val x: Int)\n"
                    )
                },
            )
            graph = signature_index.build_graph(repo, (":moduleA",))
        edges = graph.get("Payload", [])
        matches = [e for e in edges if e.member == "payload.payload" and e.inferred]
        self.assertTrue(matches, "Expected a top-level inferred edge for Payload")


if __name__ == "__main__":
    unittest.main()
