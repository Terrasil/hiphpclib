"""AMDGPU sysfs for modern absolute SCLK min/max tables and SMU14 offset tables."""
from __future__ import annotations

from pathlib import Path
import re

from .clocks import _address
from .tuning import Control


def _parse(text):
    blocks={}
    block=None
    for line in text.upper().splitlines():
        line=line.strip()
        if not line:
            continue
        if re.fullmatch("OD_[A-Z0-9_]+:",line):
            block=line[:-1]
            if block in blocks:
                raise ValueError("Duplicate OverDrive section")
            blocks[block]=[]
        elif block is not None:
            blocks[block].append(line)
    ranges={}
    for line in blocks.get("OD_RANGE",[]):
        match=re.fullmatch(r"(SCLK|SCLK_OFFSET|VDDGFX_OFFSET):\s*([+-]?\d+)\s*(MHZ|MV)\s+([+-]?\d+)\s*\3",line)
        if match:
            name,low,unit,high=match.groups()
            if name in ranges or unit!=("MV" if name=="VDDGFX_OFFSET" else "MHZ"):
                raise ValueError("Invalid OverDrive limits")
            ranges[name]=int(low),int(high)
    fields={}
    for section,unit,key in (("SCLK_OFFSET","MHZ","frequency_offset_mhz"),
                             ("VDDGFX_OFFSET","MV","voltage_offset_mv")):
        values=blocks.get("OD_"+section,[])
        if section in ranges and len(values)==1:
            m=re.fullmatch(r"([+-]?\d+)\s*"+unit,values[0])
            if m:
                fields[key]=Control(key,int(m[1]),*ranges[section])
    if "OD_SCLK" in blocks and "OD_SCLK_OFFSET" in blocks:
        raise ValueError("Ambiguous GPU clock format")
    lines=blocks.get("OD_SCLK",[])
    if "SCLK" in ranges and len(lines)==2:
        # Legacy per-level tables include a voltage. They must not be written
        # using the newer two-argument clock command.
        low=re.fullmatch(r"0:\s*(\d+)\s*MHZ",lines[0])
        high=re.fullmatch(r"1:\s*(\d+)\s*MHZ",lines[1])
        start,stop=ranges["SCLK"]
        if low and high and start>0 and int(low[1])>0:
            key="max_frequency_mhz"
            fields[key]=Control(key,int(high[1]),max(start,int(low[1])),stop)
    if not fields:
        raise OSError("No supported AMDGPU clock or voltage table with explicit bounds")
    return fields


class AMDGPU:
    name="linux-amdgpu"
    _commands={"max_frequency_mhz":"s 1","frequency_offset_mhz":"s","voltage_offset_mv":"vo"}

    def __init__(self,target,root=Path("/sys/bus/pci/devices")):
        _address(target)
        path=root/target.lower()
        if int((path/"vendor").read_text().strip(),16)!=0x1002:
            raise OSError("Not an AMD device")
        if (path/"driver").resolve(strict=True).name!="amdgpu":
            raise OSError("Not using the amdgpu driver")
        self.identity=target.lower()+":"+(path/"device").read_text().strip()
        self.od=path/"pp_od_clk_voltage"
        self.level=path/"power_dpm_force_performance_level"
        self.notes=["Requires writable AMDGPU OverDrive. Do not mix with other pending sysfs edits."]

    def _mode(self):
        mode=self.level.read_text().strip()
        if mode not in ("auto","manual"):
            raise OSError("AMDGPU power profile cannot be restored by this provider")
        return int(mode=="manual")

    def read(self):
        fields=_parse(self.od.read_text(encoding="ascii"))
        fields["_manual"]=Control("_manual",self._mode(),0,1)
        return fields

    @staticmethod
    def _command(path,cmd):
        payload=(cmd+"\n").encode("ascii")
        with path.open("wb",buffering=0) as f:
            if f.write(payload)!=len(payload):
                raise OSError("Short sysfs write")

    def write(self,name,value):
        if name=="_manual":
            if type(value) is not int or value not in (0,1):
                raise ValueError("Unknown mode")
            self._command(self.level,("auto","manual")[value])
            return
        if not self._mode():
            raise OSError("Manual mode required for OverDrive")
        control=self.read()[name]
        control.validate(value)
        cmd=self._commands[name]
        self._command(self.od,f"{cmd} {value}")
        try:
            self._command(self.od,"c")
        except BaseException:
            # Replace any staged edit with the captured value. Never issue 'r'
            # because that would discard unrelated overdrive settings.
            self._command(self.od,f"{cmd} {control.value}")
            self._command(self.od,"c")
            raise
