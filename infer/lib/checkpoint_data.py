"""Data-only adapters for inspected separation checkpoint metadata."""
from collections import OrderedDict, defaultdict
from fractions import Fraction
import importlib
import pickle
from types import ModuleType


def _name_marker(module, name):
    # Original constructors and methods are never imported. Demucs uses the
    # class name; configuration nodes retain only their stored data attributes.
    return type(name, (), {"__module__": module})


class _NumericDType:
    def __init__(self, code, *unused):
        if not isinstance(code, str):
            raise pickle.UnpicklingError("invalid numeric dtype metadata")
        self.code = code
        self.order = "="

    def __setstate__(self, state):
        if not isinstance(state, tuple) or len(state) < 2 or state[1] not in ("<", ">", "=", "|"):
            raise pickle.UnpicklingError("invalid numeric dtype state")
        self.order = state[1]

    def numeric(self):
        import numpy as np
        dtype = np.dtype(self.code).newbyteorder(self.order)
        if dtype.hasobject or dtype.fields or dtype.subdtype or dtype.kind not in "biufc":
            raise pickle.UnpicklingError("non-numeric dtype metadata is not supported")
        return dtype


def _numeric_scalar(dtype, data):
    import numpy as np
    if not isinstance(dtype, _NumericDType) or not isinstance(data, bytes):
        raise pickle.UnpicklingError("invalid numeric scalar metadata")
    dtype = dtype.numeric()
    if len(data) != dtype.itemsize:
        raise pickle.UnpicklingError("invalid numeric scalar byte count")
    return np.frombuffer(data, dtype=dtype, count=1)[0].item()


def _latin1_bytes(text, encoding):
    if not isinstance(text, str) or encoding != "latin1":
        raise pickle.UnpicklingError("unsupported checkpoint byte encoding")
    return text.encode("latin1")


def _fraction_data(numerator, denominator=1):
    # Python 3.9 pickles Fraction(str); later versions use numerator/denominator.
    if isinstance(numerator, str) and denominator == 1:
        return Fraction(numerator)
    if not isinstance(numerator, int) or not isinstance(denominator, int):
        raise pickle.UnpicklingError("invalid rational number metadata")
    return Fraction(numerator, denominator)


# GLOBAL names observed in the downloaded catalog checkpoints. None means a
# fixed, code-owned Torch symbol; other entries are inert data adapters.
SEPARATION_GLOBALS = {
    ("collections", "OrderedDict"): OrderedDict,
    ("collections", "defaultdict"): defaultdict,
    ("__builtin__", "dict"): dict,
    ("__builtin__", "list"): list,
    ("__builtin__", "long"): int,
    ("typing", "Any"): _name_marker("typing", "Any"),
    ("omegaconf.base", "ContainerMetadata"): _name_marker("omegaconf.base", "ContainerMetadata"),
    ("omegaconf.base", "Metadata"): _name_marker("omegaconf.base", "Metadata"),
    ("omegaconf.dictconfig", "DictConfig"): _name_marker("omegaconf.dictconfig", "DictConfig"),
    ("omegaconf.listconfig", "ListConfig"): _name_marker("omegaconf.listconfig", "ListConfig"),
    ("omegaconf.nodes", "AnyNode"): _name_marker("omegaconf.nodes", "AnyNode"),
    ("torch", "FloatStorage"): None,
    ("torch", "HalfStorage"): None,
    ("torch", "DoubleStorage"): None,
    ("torch", "LongStorage"): None,
    ("torch._utils", "_rebuild_tensor_v2"): None,
    ("torch.torch_version", "TorchVersion"): str,
    ("demucs.demucs", "Demucs"): _name_marker("demucs.demucs", "Demucs"),
    ("demucs.model", "Demucs"): _name_marker("demucs.model", "Demucs"),
    ("demucs.tasnet", "ConvTasNet"): _name_marker("demucs.tasnet", "ConvTasNet"),
    ("demucs.hdemucs", "HDemucs"): _name_marker("demucs.hdemucs", "HDemucs"),
    ("demucs.htdemucs", "HTDemucs"): _name_marker("demucs.htdemucs", "HTDemucs"),
    ("fractions", "Fraction"): _fraction_data,
    ("numpy", "dtype"): _NumericDType,
    ("numpy.core.multiarray", "scalar"): _numeric_scalar,
    ("_codecs", "encode"): _latin1_bytes,
}


def restricted_pickle(allowed, kind):
    class RestrictedUnpickler(pickle.Unpickler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            # PyTorch wraps Unpickler and overrides find_class for storages.
            # Bind our policy on the instance so every exact name is checked.
            self.find_class = self.allowed_class

        def allowed_class(self, module, name):
            try:
                return allowed[module, name]
            except KeyError:
                raise pickle.UnpicklingError(f"unsupported {kind} checkpoint global: {module}.{name}") from None

    module = ModuleType(f"rvc_{kind}_pickle")
    module.Unpickler = RestrictedUnpickler
    module.load = lambda source, **kwargs: RestrictedUnpickler(source, **kwargs).load()
    return module


def separation_pickle():
    allowed = {key: value if value is not None else getattr(importlib.import_module(key[0]), key[1])
               for key, value in SEPARATION_GLOBALS.items()}
    return restricted_pickle(allowed, "separation")
