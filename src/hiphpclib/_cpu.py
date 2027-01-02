"""OS CPU performance policies, independent of CPU manufacturer."""
from __future__ import annotations

import ctypes as ct
from pathlib import Path
import re
import uuid

from .tuning import Control


class CpuFreq:
    name = "linux-cpufreq"

    def __init__(self, target, root=Path("/sys/devices/system/cpu/cpufreq")):
        if not re.fullmatch(r"policy(?:0|[1-9][0-9]*)",target):
            raise ValueError("Choose a CPUFreq policy, for example policy0")
        self.base=root/target
        self.identity=target+":"+self._text("scaling_driver")+":"+self._text("related_cpus")
        self.notes=["Per policy, in kHz. scaling_cur_freq is not a setpoint."]

    def _text(self,n):
        return (self.base/n).read_text(encoding="ascii").strip()

    def read(self):
        low=int(self._text("scaling_min_freq"))
        high=int(self._text("cpuinfo_max_freq"))
        value=int(self._text("scaling_max_freq"))
        if low<=0 or low>high:
            raise OSError("Unusable CPU frequency range")
        choices=()
        if (self.base/"scaling_available_frequencies").is_file():
            choices=tuple(sorted({int(v) for v in self._text("scaling_available_frequencies").split()
                                  if low<=int(v)<=high}))
            if not choices:
                raise OSError("No available CPU frequency")
        field="max_frequency_khz"
        return {field:Control(field,value,low,high,choices=choices)}

    def write(self,name,value):
        self.read()[name].validate(value)
        (self.base/"scaling_max_freq").write_text(f"{value}\n",encoding="ascii")


_D=ct.c_uint32
_P=ct.c_void_p
_G=ct.c_ubyte*16
_SUB=_G.from_buffer_copy(uuid.UUID("54533251-82be-4824-96c1-47b60b740d00").bytes_le)
_MAX=_G.from_buffer_copy(uuid.UUID("75b0ae3f-bce0-45a7-8c89-c9611c25e100").bytes_le)


def _call(dll,name,types,*args):
    fn=getattr(dll,name)
    fn.argtypes,fn.restype=types,_D
    status=fn(*args)
    if status:
        raise OSError(status,name)


class PowerPlan:
    """Pin reads and writes to the original power plan. Never switch to a different plan."""
    name="windows-powrprof"

    def __init__(self,target):
        if target not in ("ac","dc"):
            raise ValueError("Select ac or dc power settings on Windows")
        self.source=target.upper()
        self.power=ct.WinDLL("powrprof.dll",winmode=0x800)
        self.kernel=ct.WinDLL("kernel32.dll",winmode=0x800)
        self.guid=self._active()
        self.identity=target+":"+str(uuid.UUID(bytes_le=bytes(self.guid)))
        self.notes=["PROCFREQMAX for the selected AC or DC source. Zero means no maximum. "
                    "This is a plan limit, not a measured core clock or voltage."]

    def _active(self):
        p=_P()
        _call(self.power,"PowerGetActiveScheme",(_P,ct.POINTER(_P)),None,ct.byref(p))
        if not p.value:
            raise OSError("No active power plan")
        try:
            return _G.from_buffer_copy(ct.string_at(p,16))
        finally:
            free=self.kernel.LocalFree
            free.argtypes,free.restype=(_P,),_P
            free(p)

    def _bound(self,kind):
        v=_D()
        _call(self.power,"PowerReadValue"+kind,(_P,_P,_P,ct.POINTER(_D)),
              None,_SUB,_MAX,ct.byref(v))
        return v.value

    def read(self):
        v=_D()
        _call(self.power,"PowerRead"+self.source+"ValueIndex",(_P,_P,_P,_P,ct.POINTER(_D)),
              None,self.guid,_SUB,_MAX,ct.byref(v))
        low,high,step=(self._bound(x) for x in ("Min","Max","Increment"))
        # Some systems store the uncapped sentinel below the ordinary range.
        if not step or not high:
            raise OSError("Invalid processor policy range")
        return {"max_frequency_mhz":Control("max_frequency_mhz",v.value,low,high,step,
                                           zero_is_unlimited=True)}

    def write(self,name,value):
        if name!="max_frequency_mhz" or type(value) is not int:
            raise ValueError("Expected integer CPU limit in MHz")
        self.read()[name].validate(value)
        if bytes(self._active())!=bytes(self.guid):
            raise RuntimeError("The active power plan changed")
        _call(self.power,"PowerWrite"+self.source+"ValueIndex",(_P,_P,_P,_P,_D),
              None,self.guid,_SUB,_MAX,value)
        if bytes(self._active())!=bytes(self.guid):
            raise RuntimeError("The active power plan changed during the write")
        _call(self.power,"PowerSetActiveScheme",(_P,_P),None,self.guid)
