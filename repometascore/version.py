import importlib.metadata


def tool_version() -> str:
    """Version of the installed package; 'unknown' when run from a source tree."""
    try:
        return importlib.metadata.version('repometascore')
    except importlib.metadata.PackageNotFoundError:
        return 'unknown'
