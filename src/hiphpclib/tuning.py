"""Driver-backed, scoped tuning. Importing the module never loads a GPU driver."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

__all__ = ["Control", "RestoreError", "targets", "inspect", "plan", "temporary", "recover"]


def targets() -> list[tuple[str, str]]:
    """List local candidates. Use inspect() to check for readable settings."""
    from ._inventory import targets as discover
    return discover()


@dataclass(frozen=True)
class Control:
    """A *setting* in the units given by name, not a sensor sample."""
    name: str
    value: int
    minimum: int
    maximum: int
    step: int = 1
    choices: tuple[int, ...] = ()
    zero_is_unlimited: bool = False

    def __post_init__(self):
        if not self.name or any(type(v) is not int for v in
                                (self.value,self.minimum,self.maximum,self.step,*self.choices)):
            raise ValueError("Invalid driver descriptor")
        if self.step <= 0 or self.minimum > self.maximum:
            raise ValueError(f"{self.name}: invalid range")
        if self.zero_is_unlimited and self.name != "max_frequency_mhz":
            raise ValueError("Invalid unlimited setting")
        if self.choices and (tuple(sorted(set(self.choices))) != self.choices or
                             self.choices[0] < self.minimum or self.choices[-1] > self.maximum):
            raise ValueError("Invalid discrete clock list")
        self.validate(self.value)

    def validate(self, value: int) -> None:
        if self.zero_is_unlimited and type(value) is int and value == 0:
            return
        if type(value) is not int or not self.minimum <= value <= self.maximum:
            raise ValueError(f"{self.name}: expected integer in [{self.minimum}, {self.maximum}]")
        if (value-self.minimum) % self.step or self.choices and value not in self.choices:
            raise ValueError(f"{self.name}: unsupported step or discrete value")


class RestoreError(RuntimeError):
    """Restoration was not verified. Do not start another run."""


def _check_target(vendor, target):
    if not isinstance(target,str):
        raise ValueError("Specify a target")
    if vendor == "cpu" and re.fullmatch(r"ac|dc|policy(?:0|[1-9][0-9]*)",target):
        return target
    if vendor in ("amd","nvidia","intel") and re.fullmatch(
            r"[0-9a-f]{4}:[0-9a-f]{2}:[01][0-9a-f]\.[0-7]",target,re.I):
        return target.lower()
    raise ValueError("Expected cpu/ac, cpu/dc, cpu/policyN or amd|intel|nvidia with full PCI BDF")


def _driver(vendor,target):
    if sys.platform not in ("win32","linux"):
        raise NotImplementedError(f"No native tuning provider for {sys.platform}")
    if vendor=="cpu":
        from ._cpu import PowerPlan, CpuFreq
        return (PowerPlan if sys.platform=="win32" else CpuFreq)(target)
    if vendor=="amd" and sys.platform=="win32":
        from ._amd_windows import AMDWindows
        return AMDWindows(target)
    if vendor=="amd":
        from ._amd_linux import AMDGPU
        return AMDGPU(target)
    if vendor=="nvidia":
        from ._nvidia import NvidiaGPU
        return NvidiaGPU(target)
    if vendor=="intel":
        from ._intel import IntelGPU
        return IntelGPU(target)
    raise ValueError("Unknown hardware vendor")


def _state(driver):
    controls=driver.read()
    if not controls or any(not isinstance(c,Control) or c.name != n for n,c in controls.items()):
        raise RuntimeError("Driver exposed no restorable controls")
    return controls


def _values(driver):
    return {k:c.value for k,c in _state(driver).items()}


_active=set()
_mutex=threading.Lock()


@contextmanager
def _exclusive(key):
    # Also lock across processes of the same OS user. Never delete an open lock.
    with _mutex:
        if key in _active:
            raise RuntimeError("This device is already in a tuning session")
        _active.add(key)
    try:
        folder=Path.home()/".hiphpclib"/"locks"
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        with (folder/(key.replace(':','_')+'.lock')).open('a+b') as stream:
            if sys.platform=="win32":
                import msvcrt
                if stream.tell()==0:
                    stream.write(b'0')
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield
    finally:
        with _mutex:
            _active.remove(key)


@contextmanager
def _backend(vendor,target):
    backend=_driver(vendor,target)
    try:
        yield backend
    finally:
        close=getattr(backend,"close",None)
        if close is not None:
            close()


def _describe(vendor,target,driver,fields):
    result=dict(vendor=vendor,target=target,backend=driver.name,
                identity=getattr(driver,"identity",target),
                controls={k:asdict(c) for k,c in fields.items() if not k.startswith("_")})
    notes=getattr(driver,"notes",None)
    if notes:
        result["notes"]=notes
    return result


def inspect(vendor:str,target:str)->dict:
    """Read settings without testing write permission or changing the hardware."""
    target=_check_target(vendor,target)
    with _backend(vendor,target) as driver:
        return _describe(vendor,target,driver,_state(driver))


def _plan(fields,requested,allow_increase):
    if not requested:
        raise ValueError("Request at least one setting")
    changes={}
    for name,value in requested.items():
        if name.startswith("_") or name not in fields:
            raise ValueError(f"Unsupported setting: {name}")
        c=fields[name]
        c.validate(value)
        if c.value==value:
            continue
        if not allow_increase and (value>c.value or ('offset_' in name and value>0)):
            # An AC/DC CPU frequency cap of zero denotes no cap.
            if not (c.zero_is_unlimited and c.value==0 and value>0):
                raise ValueError(f"{name}: increase requires allow_increase=True")
        if c.zero_is_unlimited and value==0 and not allow_increase:
            raise ValueError("Removing a limit requires allow_increase=True")
        changes[name]=value
    if not changes:
        raise ValueError("Requested settings already active")
    if "_manual" in fields and fields["_manual"].value==0:
        changes={"_manual":1,**changes}
    return changes


def plan(vendor:str,target:str,*,allow_increase:bool=False,**settings:int)->dict:
    """Validate a request without performing any writes."""
    target=_check_target(vendor,target)
    with _backend(vendor,target) as d:
        fields=_state(d)
        return dict(**_describe(vendor,target,d,fields),
                    planned=_plan(fields,settings,allow_increase is True))


def _save(path,record,*,new=False):
    if path is None:
        return
    path=Path(path)
    data=json.dumps(record,allow_nan=False,indent=2)+"\n"
    if new:
        with path.open('x',encoding='utf-8') as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        return
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile('w',dir=path.parent,encoding='utf-8',delete=False) as fp:
        temp=Path(fp.name)
        fp.write(data)
        fp.flush()
        os.fsync(fp.fileno())
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def _rollback(driver,record,attempted,journal):
    problems=[]
    for name in reversed(attempted):
        want=record["before"][name]
        try:
            now=_values(driver)[name]
        except Exception:
            # Even a failed read following a write must not prevent a restore attempt.
            now=None
        if now==want:
            continue
        try:
            driver.write(name,want)
            if _values(driver)[name]!=want:
                raise RuntimeError("read-back differs")
        except Exception as exc:
            problems.append(f"{name}: {exc}")
    try:
        record["after"]=_values(driver)
        if record["after"]!=record["before"]:
            problems.append("snapshot mismatch")
    except Exception as exc:
        problems.append(str(exc))
    record["state"]="restore_failed" if problems else "restored"
    record["restore_errors"]=problems
    _save(journal,record)
    if problems:
        raise RestoreError("Device restoration not verified: "+" / ".join(problems))


@contextmanager
def temporary(vendor: str, target: str, *, confirm: bool = False, allow_increase: bool = False,
              journal: Path | str | None = None, expected_plan: dict | None = None,
              **settings: int) -> Iterator[dict]:
    """Apply validated settings, verify, then restore on normal exit or a Python exception.

    Only writes the requested fields plus required AMDGPU manual mode. For a
    multi-device session use contextlib.ExitStack. Keep a journal for crash recovery.
    Pass the output of plan() to expected_plan to reject stale previews before writing.
    """
    if confirm is not True:
        raise ValueError("Changing hardware requires confirm=True. Use plan() to preview.")
    target=_check_target(vendor,target)
    with _exclusive(vendor+'-'+target),_backend(vendor,target) as driver:
        fields=_state(driver)
        changes=_plan(fields,settings,allow_increase is True)
        described = _describe(vendor, target, driver, fields)
        if expected_plan is not None and dict(**described, planned=changes) != expected_plan:
            raise RuntimeError("The target, settings or supported controls changed since plan()")
        before={k:c.value for k,c in fields.items()}
        record = dict(format=1, **described, state="prepared", before=before, changes=changes)
        _save(journal,record,new=True)
        attempted=[]
        expected=before.copy()
        try:
            for name,value in changes.items():
                current=_state(driver)
                if {k:c.value for k,c in current.items()}!=expected:
                    raise RuntimeError("Settings changed before write")
                current[name].validate(value)
                attempted.append(name)
                driver.write(name,value)
                expected[name]=value
                record["applied"]=_values(driver)
                if record["applied"]!=expected:
                    raise RuntimeError(f"{name}: driver read-back mismatch")
            record["state"]="active"
            _save(journal,record)
            from copy import deepcopy
            yield deepcopy(record)
        finally:
            if attempted:
                _rollback(driver,record,attempted,journal)


def recover(journal:Path|str,*,confirm:bool=False)->dict:
    """Restore a trusted local journal after interruption. Refuse an unrelated state."""
    if confirm is not True:
        raise ValueError("Recovery requires confirm=True")
    record=json.loads(Path(journal).read_text(encoding="utf-8"))
    if record.get("format")!=1 or record.get("state") not in ("prepared","active","restore_failed"):
        raise ValueError("Not a pending tuning journal")
    vendor=record['vendor']
    target=_check_target(vendor,record['target'])
    with _exclusive(vendor+'-'+target),_backend(vendor,target) as driver:
        fields=_state(driver)
        if (record['backend']!=driver.name or record['identity']!=getattr(driver,"identity",target)
                or set(record['before'])!=set(fields) or not record['changes'].keys()<=fields.keys()):
            raise ValueError("Target, identity or controls changed")
        for key,c in fields.items():
            previous=record['before'][key]
            desired=record['changes'].get(key,previous)
            c.validate(previous)
            c.validate(desired)
            if c.value not in (previous,desired):
                raise ValueError(f"Unrecognized current setting: {key}")
        _rollback(driver,record,list(record['changes']),journal)
        return record
