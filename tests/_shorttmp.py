"""One short temp dir for tests whose paths must stay short (AF_UNIX sockets)."""
import os
import tempfile

import pytest

LIMIT = 100


def short_tmp(prefix: str, tail: str = "s" * 24) -> str:
    """A fresh dir d with len(d/tail) <= 100 bytes.

    Tries $SESSIONVOICE_TEST_SHORT_DIR, then /tmp, then tempfile.gettempdir().
    """
    bases = []
    override = os.environ.get("SESSIONVOICE_TEST_SHORT_DIR")
    if override:
        bases.append(override)
    bases.append("/tmp")
    bases.append(tempfile.gettempdir())
    for base in bases:
        try:
            os.makedirs(base, exist_ok=True)
            d = tempfile.mkdtemp(prefix=prefix, dir=base)
        except OSError:
            continue
        if len(os.fsencode(os.path.join(d, tail))) <= LIMIT:
            return d
        os.rmdir(d)
    pytest.fail("no short temp dir fits the 100-byte socket limit: "
                "set SESSIONVOICE_TEST_SHORT_DIR to a short writable folder")
