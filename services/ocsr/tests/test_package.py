import os
import subprocess
import sys

import decimer_ocsr


def test_package_imports() -> None:
    assert decimer_ocsr.__version__ == "0.1.0"


def test_importing_the_package_loads_no_model_library() -> None:
    # The models are loaded by `OcsrModel.load()`; importing the service stays fast.
    code = (
        "import sys, decimer_ocsr, decimer_ocsr.model, decimer_ocsr.app\n"
        "bad = [m for m in ('DECIMER', 'onnxruntime', 'tensorflow') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True, timeout=60, env=dict(os.environ))
