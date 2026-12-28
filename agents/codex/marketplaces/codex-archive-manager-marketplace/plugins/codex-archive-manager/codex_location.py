"""Locate the registered Microsoft Store Codex installation without changing ACLs."""
import os, pathlib, re, subprocess
def candidates():
    paths=[]
    if os.name=="nt":
        ps=pathlib.Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        command="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); Get-AppxPackage -Name OpenAI.Codex | ForEach-Object { $_.InstallLocation }"
        try:
            result=subprocess.run([str(ps),"-NoProfile","-NonInteractive","-Command",command],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="utf-8",errors="replace",timeout=12,check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            for line in result.stdout.splitlines():
                folder=pathlib.Path(line.strip())
                if folder.is_absolute() and re.fullmatch(r"OpenAI\.Codex_[\w.]+",folder.name,re.I):
                    exe=folder/"app"/"resources"/"codex.exe"
                    if exe.is_file(): paths.append(exe)
        except (OSError,subprocess.SubprocessError): pass
    if not paths:
        try:paths=list((pathlib.Path(os.environ.get("ProgramFiles",r"C:\Program Files"))/"WindowsApps").glob("OpenAI.Codex_*/app/resources/codex.exe"))
        except OSError:pass
    def version(p):
        m=re.search(r"OpenAI\.Codex_([\d.]+)_",str(p),re.I)
        return tuple(map(int,m[1].split("."))) if m else ()
    return sorted(set(paths),key=version,reverse=True)
