"""Run the light speech server: VENV/bin/python -I .../ears/lightrun.py --models DIR

The python is the speech venv's, which holds the engines and not this package. So this file is
run by its path, and brings in `ears` from its own folder and nothing else from beside it: the
folder round it may be the kit's site-packages, whose numpy is built for another python.
"""
import sys

if __package__ in (None, ""):
    import importlib.util
    import pathlib

    _here = pathlib.Path(__file__).resolve().parent
    _spec = importlib.util.spec_from_file_location("ears", _here / "__init__.py",
                                                   submodule_search_locations=[str(_here)])
    sys.modules["ears"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["ears"])


def main(argv=None) -> int:
    import argparse
    import time

    from ears import lightengines, lightspeech

    ap = argparse.ArgumentParser(prog="lightrun", description="The light speech server, on this computer alone.")
    ap.add_argument("--models", required=True, help="the folder the models are in")
    ap.add_argument("--port", type=int, default=lightspeech.PORT)
    args = ap.parse_args(argv)
    began = time.monotonic()
    try:
        lightspeech.look_at(args.port)
        hear, speak = lightengines.load(args.models)
        server = lightspeech.make_server(hear, speak, port=args.port)
    except Exception as e:
        print(f"lightspeech: not started: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        return 1
    print(f"lightspeech: ready on http://127.0.0.1:{server.server_address[1]} "
          f"after {time.monotonic() - began:.1f} s", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
