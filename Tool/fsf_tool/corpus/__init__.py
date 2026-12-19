import shutil

from .compile import compile_jobs, emit, finalize
from .inputs import audit, build, prepare
from .measure import measure


def run(args):
    if args.repeats < 1 or args.workers < 1:
        raise ValueError("Workers and repeats must be positive.")
    root = args.output.resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("Use a new or empty output directory.")
    if args.java:
        if not (
            args.fsf and args.fsf.is_file() and args.java.is_file() and args.java.suffix == ".java"
        ):
            raise ValueError(
                "Use --java and --fsf with a Java source and paired text specification."
            )
        dataset = root / "source"
        folder = dataset / "Custom" / args.java.stem
        folder.mkdir(parents=True)
        shutil.copyfile(args.java, folder / args.java.name)
        shutil.copyfile(args.fsf, folder / args.java.with_suffix(".fsf.txt").name)
    else:
        dataset = args.dataset.resolve()
        if args.fsf or not dataset.is_dir() or root.is_relative_to(dataset):
            raise ValueError("Use --dataset alone with an output directory outside the dataset.")
    inputs = root / "inputs"
    inventory = inputs / "inventory.json"
    prepare(dataset, inputs, 500)
    if not args.slice_only:
        audit(inventory, root / "domains", 500, 2000)
        build(root, min(args.workers, 4))
    out = root / "build"
    rows, jobs = emit(inventory, out)
    compile_jobs(jobs, min(3, args.workers))
    finalize(rows, inventory, out, jobs)
    if not args.slice_only:
        measure(root, args.workers, args.repeats, 0 if args.paths_only else 32)
