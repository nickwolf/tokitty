import pathlib
import warnings

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_sources_compile_without_syntax_warnings():
    """Compiling the package and tests must not emit SyntaxWarning."""
    paths = sorted([*ROOT.glob("tokitty/**/*.py"), *ROOT.glob("tests/**/*.py")])
    assert paths
    for path in paths:
        source = path.read_text(encoding="utf-8")
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            compile(source, str(path), "exec")
