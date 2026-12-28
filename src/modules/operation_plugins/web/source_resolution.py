"""Shared source-only declaration and input-resolution policy for web modules."""

SOURCE_RESOLUTION_POLICY = """## Source-backed request resolution
An isolated URL string is a candidate, not a supported request declaration. A URL demonstrably
used by a rendered anchor, navigation handler, or request call can establish a declared request
when the method and inputs are supported. Ambiguous navigation remains uncertain. A rendered
navigation link does not require an additional API transport call or HTTP capture to establish
its declaration. Retain inferred provenance; execution, successful behavior and authorization
remain unproven. Readable artifacts and schema validity alone do not establish semantic support.
For unresolved inputs inspect the relevant function, constants and callers in retained scoped
sources. A concrete caller argument can establish an input binding without target execution;
cite evidence for both its value and use in input_binding_evidence. Preserve the assigned method
and literal inputs. Inspect only context needed to resolve the identified concern within the
existing repair allowance, rather than repeating broad source research.
Synthetic placeholders are unresolved representations, not literal source expressions or concrete
executable bindings. Retain the actual supported source expression and an exact subject/target
unassessed gap with an evidence-backed reason if concrete inputs cannot be established. A justified
gap can complete source resolution when the frozen criterion permits it; it never proves execution.
"""


def source_resolution_policy(module: str) -> str:
    """Return shared guidance only for the modules owning this source-resolution contract."""
    return SOURCE_RESOLUTION_POLICY if module in {"web", "web_recon"} else ""
