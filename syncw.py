import os
import time
import json
from ftplib import FTP, error_perm
from pathlib import Path
from typing import Dict, Any
from datetime import datetime

# ====== CONFIG ======
LOCAL_DIR = r"C:\Aulas"
STATE_FILE = r"C:\Aulas\sync_state.json"

FTP_HOST = ""
FTP_USER = ""
FTP_PASS = ""
FTP_BASE_DIR = ""  # pasta no FTP

INTERVAL_SECONDS = 60           # 5 minutos
MIN_STABLE_SECONDS = 15          # só envia se não mudou nos últimos X segundos
# ====================


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="pt-br">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Aulas disponíveis</title>
  <style>
    body { font-family: Arial, sans-serif; background:#f4f6f8; padding:40px; }
    h1 { color:#111; margin:0 0 8px 0; }
    .sub { color:#555; margin:0 0 18px 0; }
    table { width:100%; max-width:900px; border-collapse:collapse; background:#fff; }
    th, td { padding:12px; border-bottom:1px solid #e6e6e6; }
    th { background:#0b66c3; color:#fff; text-align:left; }
    a { color:#0b66c3; text-decoration:none; font-weight:bold; }
    a:hover { text-decoration:underline; }
    .wrap { max-width: 980px; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>📚 Aulas disponíveis</h1>
    <p class="sub">Última atualização: <b>{{UPDATED_AT}}</b></p>

    <table>
      <tr>
        <th>Arquivo</th>
        <th>Tamanho</th>
        <th>Download</th>
      </tr>
      {{ROWS}}
    </table>
  </div>
</body>
</html>
"""


def load_state(path: str) -> Dict[str, Any]:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_state(path: str, state: Dict[str, Any]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def file_fingerprint(p: Path) -> Dict[str, Any]:
    st = p.stat()
    return {"size": st.st_size, "mtime": int(st.st_mtime)}


def is_stable_enough(p: Path) -> bool:
    age = time.time() - p.stat().st_mtime
    return age >= MIN_STABLE_SECONDS


def iter_files(base: Path):
    # Sem subpastas: apenas arquivos diretos em C:\Aulas
    yield from (p for p in base.glob("*") if p.is_file())


def ftp_ensure_dir(ftp: FTP, remote_dir: str):
    if remote_dir.startswith("/"):
        ftp.cwd("/")
        remote_dir = remote_dir[1:]

    parts = [p for p in remote_dir.split("/") if p]
    for part in parts:
        try:
            ftp.cwd(part)
        except error_perm:
            ftp.mkd(part)
            ftp.cwd(part)


def ftp_upload_file(ftp: FTP, local_path: Path, remote_path: str):
    remote_path = remote_path.replace("\\", "/")
    remote_dir = os.path.dirname(remote_path)
    remote_name = os.path.basename(remote_path)

    if remote_dir:
        ftp_ensure_dir(ftp, remote_dir)

    with open(local_path, "rb") as f:
        ftp.storbinary(f"STOR {remote_name}", f)


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} PB"


def generate_index_html(base: Path) -> bool:
    """
    Gera C:\\Aulas\\index.html com links para os arquivos.
    Retorna True se o arquivo realmente mudou (pra evitar reupload sem necessidade).
    """
    exclude = {"sync_state.json", "index.html"}  # index é gerado; não entra na lista

    files = []
    for p in sorted(base.glob("*")):
        if not p.is_file():
            continue
        if p.name.lower() in exclude:
            continue
        files.append(p)

    rows = []
    for p in files:
        size = human_size(p.stat().st_size)
        # link relativo (mesma pasta no site/FTP)
        rows.append(
            f"<tr>"
            f"<td>{p.name}</td>"
            f"<td>{size}</td>"
            f"<td><a href=\"{p.name}\" download>Baixar</a></td>"
            f"</tr>"
        )

    updated_at = datetime.now().strftime("%d/%m/%Y %H:%M")
    html = HTML_TEMPLATE.replace("{{UPDATED_AT}}", updated_at).replace("{{ROWS}}", "\n".join(rows))

    out = base / "index.html"
    old = out.read_text(encoding="utf-8") if out.exists() else ""

    # Evita regravar se só mudou o timestamp: vamos comparar ignorando a linha de "Última atualização"
    def normalize(s: str) -> str:
        # remove o valor do UPDATED_AT pra comparação estável
        return s.replace(updated_at, "{{UPDATED_AT}}")

    if old:
        # tentar extrair o timestamp antigo e normalizar
        # (simples: remove tudo entre <b> e </b> na linha de atualização)
        # se falhar, cai na comparação normal
        try:
            import re
            old2 = re.sub(r"(Última atualização:\s*<b>)(.*?)(</b>)", r"\1{{UPDATED_AT}}\3", old, flags=re.I)
            new2 = re.sub(r"(Última atualização:\s*<b>)(.*?)(</b>)", r"\1{{UPDATED_AT}}\3", html, flags=re.I)
            if old2 == new2:
                return False
        except Exception:
            pass

    # Se chegou aqui, mudou de verdade (lista/estilo/etc)
    out.write_text(html, encoding="utf-8")
    return True


def sync_once():
    base = Path(LOCAL_DIR)
    if not base.exists():
        print(f"[ERRO] Pasta não existe: {LOCAL_DIR}")
        return

    state = load_state(STATE_FILE)

    # 1) gera/atualiza o index.html
    changed_index = generate_index_html(base)
    index_path = base / "index.html"

    ftp = FTP(FTP_HOST, timeout=30)
    ftp.login(FTP_USER, FTP_PASS)

    # Garante pasta base no FTP
    ftp_ensure_dir(ftp, FTP_BASE_DIR)

    # 2) se o index mudou, sobe ele primeiro (sem checar estabilidade)
    if index_path.exists() and changed_index:
        rel = "index.html"
        fp = file_fingerprint(index_path)
        remote_full = f"{FTP_BASE_DIR.rstrip('/')}/{rel}"

        try:
            ftp.cwd("/")
            ftp_upload_file(ftp, index_path, remote_full)
            state[rel] = fp
            print("[OK] Enviado: index.html")
        except Exception as e:
            print(f"[FALHA] index.html -> {e}")

    uploaded, skipped, unstable = 0, 0, 0

    # 3) agora envia os demais arquivos
    for p in iter_files(base):
        rel = p.name

        # pula arquivos internos
        if rel.lower() in ("sync_state.json", "index.html"):
            continue

        # não tenta enviar arquivo recém-modificado (possivelmente em uso)
        if not is_stable_enough(p):
            unstable += 1
            continue

        fp = file_fingerprint(p)
        prev = state.get(rel)

        if prev == fp:
            skipped += 1
            continue

        remote_full = f"{FTP_BASE_DIR.rstrip('/')}/{rel}"

        try:
            ftp.cwd("/")
            ftp_upload_file(ftp, p, remote_full)
            state[rel] = fp
            uploaded += 1
            print(f"[OK] Enviado: {rel}")
        except Exception as e:
            print(f"[FALHA] {rel} -> {e}")

    ftp.quit()
    save_state(STATE_FILE, state)

    print(f"[Resumo] enviados={uploaded} ignorados={skipped} aguardando_estabilizar={unstable}")



def main():
    while True:
        try:
            sync_once()
        except Exception as e:
            print(f"[ERRO GERAL] {e}")
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
