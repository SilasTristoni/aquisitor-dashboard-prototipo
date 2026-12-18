"""Names and collision-safe publication of generated reports under the configured root."""

import errno
import os
import re
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.core.config import get_settings

FORMATS = {"pdf", "xlsx", "csv", "png", "jpeg", "html"}
_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)", re.I)


def filename(name: str, extension: str, session_id: int | None = None) -> str:
    if extension not in FORMATS:
        raise ValueError("Formato de exportação inválido")
    stem = unicodedata.normalize("NFC", name)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "-", stem).strip(" .")
    stem = re.sub(r"(?:\.(?:pdf|xlsx|csv|png|jpe?g|html))+$", "", stem, flags=re.I)
    # Bound both NTFS UTF-16 units and the UTF-8 directory entry on other filesystems.
    stem = stem[:100].encode("utf8")[:180].decode("utf8", "ignore").strip(" .")
    if not stem.strip(" -._"):
        stem = f"sessao-{session_id}" if session_id else "relatorio"
    if _RESERVED.match(stem):
        stem = "_" + stem
    return f"{stem}.{extension}"


def report_folder() -> Path:
    data = os.environ.get("THERMOPOWER_APP_DATA_DIR")
    root = Path(
        os.environ.get("THERMOPOWER_REPORT_OUTPUT_DIRECTORY")
        or (Path(data) / "reports" if data else get_settings().report_output_directory)
    ).resolve()
    now = datetime.now(ZoneInfo("America/Sao_Paulo"))
    folder = root / now.strftime("%Y") / now.strftime("%m")
    if not folder.resolve().is_relative_to(root):
        raise PermissionError("Pasta de relatórios fora do diretório configurado")
    return folder


def save(content: bytes, name: str) -> Path:
    folder = report_folder()
    if Path(name).name != name or name in {"", ".", ".."}:
        raise ValueError("Nome inválido")
    folder.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(dir=folder, prefix=".thermopower-", suffix=".tmp")
    temporary = Path(raw)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        base = Path(name)
        for number in range(1, 10001):
            final = folder / (name if number == 1 else f"{base.stem} ({number}){base.suffix}")
            try:
                if os.name == "nt":
                    os.rename(temporary, final)  # Windows refuses an existing destination.
                else:
                    os.link(temporary, final)
                return final
            except FileExistsError:
                continue
        raise OSError(errno.EEXIST, "Já existem muitos arquivos com esse nome")
    finally:
        temporary.unlink(missing_ok=True)
