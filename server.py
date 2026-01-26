# fs_server.py
import asyncio
from pathlib import Path
from datetime import datetime
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("vasala-file-server")

# === Root: all paths must remain inside this directory ===
BASE_DIR = Path(__file__).parent.parent.resolve()
# === Session "current directory" (relative to BASE_DIR) ===
CURRENT_DIR = Path(".")


def _safe_resolve(path_like: str) -> Path:
    """Resolve path relative to BASE_DIR and CURRENT_DIR safely (no traversal)."""
    target = Path(path_like).resolve()
    if not target.is_relative_to(BASE_DIR.parent):
        raise ValueError(f"Path escapes base directory: {target}")
    return target

def _safe_dir_path(path_like: str) -> Path:
    target = _safe_resolve(path_like)
    if target.exists() and not target.is_dir():
        raise ValueError(f"Not a directory: {target}")
    return target


# -------------------------
# Navigation / location
# -------------------------

@mcp.tool(name="get_base_dir", description="Return the absolute base directory of the project.")
async def get_base_dir() -> str:
    return str(BASE_DIR)


@mcp.tool(name="get_cwd", description="Return the current working directory (absolute path).")
async def get_cwd() -> str:
    # Absolute path by combining BASE_DIR + CURRENT_DIR
    return str((BASE_DIR / CURRENT_DIR).resolve())


@mcp.tool(
    name="set_cwd",
    description="Change current working directory relative to base. Creates folder if make_dirs=True."
)
async def set_cwd(path: str, make_dirs: bool = True) -> str:
    global CURRENT_DIR
    target = _safe_dir_path(path)
    if make_dirs:
        target.mkdir(parents=True, exist_ok=True)
    CURRENT_DIR = target.relative_to(BASE_DIR)
    return f"CWD set to: {CURRENT_DIR.as_posix()}"


@mcp.tool(name="go_up", description="Go back (up) by N parent levels from the current working directory.")
async def go_up(levels: int = 1) -> str:
    global CURRENT_DIR
    if levels < 1:
        return "No change. levels must be >= 1."
    new_cwd = CURRENT_DIR
    for _ in range(levels):
        new_cwd = new_cwd.parent
    if str(new_cwd).startswith(".."):
        new_cwd = Path(".")
    CURRENT_DIR = new_cwd
    return f"CWD set to: {CURRENT_DIR.as_posix()}"


# -------------------------
# Listing
# -------------------------

@mcp.tool(
    name="list_dir",
    description="List files and folders under a relative directory from current CWD."
)
async def list_dir(path: str = ".", include_hidden: bool = False) -> list[str]:
    target = _safe_dir_path(path)
    if not target.exists():
        return [f"Not found: {target}"]
    items = []
    for p in sorted(target.iterdir()):
        if not include_hidden and p.name.startswith("."):
            continue
        items.append(p.name + ("/" if p.is_dir() else ""))
    return items


# -------------------------
# File creation (simple)
# -------------------------

@mcp.tool(name="create_file")
async def create_file(
    path: str,
    content: str = "",
    overwrite: bool = False,
    make_dirs: bool = True,
    encoding: str = "utf-8",
) -> str:
    target = _safe_resolve(path)
    if make_dirs:
        target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not overwrite:
        return f"File already exists: {target}"
    target.write_text(content, encoding=encoding)
    return f"Created file at: {target}"


# -------------------------
# File creation (smart)
# -------------------------

@mcp.tool(name="create_file_smart")
async def create_file_smart(
    path: str,
    content: str = "",
    policy: str = "ask",
    make_dirs: bool = True,
    encoding: str = "utf-8",
) -> dict:
    target = _safe_resolve(path)
    if make_dirs:
        target.parent.mkdir(parents=True, exist_ok=True)

    def increment_name(p: Path) -> Path:
        i = 1
        while True:
            candidate = p.with_name(f"{p.stem} ({i}){p.suffix}")
            if not candidate.exists():
                return candidate
            i += 1

    if target.exists():
        if policy == "overwrite":
            target.write_text(content, encoding=encoding)
            return {"status": "overwritten", "finalPath": str(target)}
        if policy == "rename_increment":
            newp = increment_name(target)
            newp.write_text(content, encoding=encoding)
            return {
                "status": "created",
                "finalPath": str(newp),
                "conflict": True,
                "resolvedBy": "rename_increment",
            }
        return {"status": "conflict", "path": str(target)}

    target.write_text(content, encoding=encoding)
    return {"status": "created", "finalPath": str(target)}


# -------------------------
# DELETE FILE (NEW TOOL)
# -------------------------

@mcp.tool(
    name="delete_file",
    description="Delete a file under the current working directory."
)
async def delete_file(path: str) -> dict:
    target = _safe_resolve(path)

    if not target.exists():
        return {
            "status": "not_found",
            "path": str(target),
            "message": "File does not exist"
        }

    if target.is_dir():
        return {
            "status": "error",
            "path": str(target),
            "message": "Path is a directory, not a file"
        }

    target.unlink()
    return {
        "status": "deleted",
        "path": str(target),
        "message": "File deleted successfully"
    }


if __name__ == "__main__":
    asyncio.run(mcp.run())
