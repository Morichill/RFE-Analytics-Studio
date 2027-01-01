import sys

from .cli_output import CLI_COMMANDS


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "diagnose-install":
        from .installation_diagnostics import main as command
        return command(args[1:])
    if args and args[0] == "check-archive-update":
        from .archive_compatibility import main as command
        return command(args[1:])
    if args and args[0] in CLI_COMMANDS:
        from .cli import main as command
        return command(args)
    from .app import main as launch
    return launch(args)


if __name__ == "__main__":
    raise SystemExit(main())
