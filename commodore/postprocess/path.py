from pathlib import Path


def filter_output_dir(work_dir: Path, instance: str, path):
    """Compute directory in which to apply filter"""
    # NOTE(sg): To ensure correctness of the check below, we need to resolve `idir` as well as
    # `odir` to account for `work_dir` being a relative path or `compiled` being a symlink.
    idir = (work_dir / "compiled" / instance).resolve()
    odir = (idir / path).resolve()
    if not odir.is_relative_to(idir):
        raise ValueError(
            f"Builtin filter called on path {odir} which isn't a subdirectory "
            + f"of the component instance output directory {idir}"
        )
    return odir
