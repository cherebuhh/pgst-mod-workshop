"""Собирает catalog.json: считает размеры и SHA-256 файлов в mods/<id>/.

Запуск:
    python tools/build_catalog.py
    python tools/build_catalog.py --base-url https://github.com/USER/REPO/releases/download/mods

Если указан --base-url, каждому файлу прописывается ссылка на ассет релиза
с именем "<id>__<имя файла>".
"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODS_DIR = ROOT / "mods"

GAME = {
    "name": "Pukey Goddess Shot Trick",
    "appid": "4150720",
    "builds": {"27263398": "1.0.1", "27430232": "1.0.2"},
}

MODS = [
    {
        "id": "baltika",
        "name": "Балтика вместо бутылок",
        "version": "1.0",
        "author": "cherebuhh",
        "category": "Текстуры",
        "description": "Заменяет все бутылки алкоголя на банки «Балтики» по крепости: 0, 3, 7, 8 и 9.",
        "details": (
            "12 текстур 1500×1500: вода → Балтика 0, слабый алкоголь → 3, крепкий → 7, "
            "Astarquila → 8, Hellspirytus → 9.\n\n"
            "Ставится в Content\\Paks\\BaltikaCansMod, файлы игры не меняет."
        ),
        "builds": ["27263398", "27430232"],
        "preview": "preview.png",
        "files": [
            "BaltikaCansMod/BaltikaCans_P.pak",
            "BaltikaCansMod/BaltikaCans_P.ucas",
            "BaltikaCansMod/BaltikaCans_P.utoc",
        ],
        "big": False,
    },
    {
        "id": "ru_vo",
        "name": "Русская озвучка",
        "version": "1.0",
        "author": "PukeyGoddessRuVO",
        "category": "Озвучка",
        "description": "Русская озвучка игры (PukeyGoddessRuVO_P).",
        "details": (
            "Русская озвучка персонажей (PukeyGoddessRuVO_P).\n\n"
            "Кладётся в корень Content\\Paks. Совместимость с 1.0.2 проверена запуском игры."
        ),
        "builds": ["27263398", "27430232"],
        "preview": "preview.png",
        "files": [
            "PukeyGoddessRuVO_P.pak",
            "PukeyGoddessRuVO_P.ucas",
            "PukeyGoddessRuVO_P.utoc",
        ],
        "big": True,
    },
    {
        "id": "senko_model",
        "name": "Моделька Сенко",
        "version": "1.0",
        "author": "Senko",
        "category": "Текстуры",
        "description": "Заменяет текстуры персонажа на Сенко (SenkoTextureMod, 322 текстуры).",
        "details": (
            "Текстурный мод Сенко (SenkoTextureMod, 322 текстуры).\n\n"
            "Ставится в Content\\Paks\\SenkoTextureMod. Сочетается с «Имена Сенко» и «Сцены Сенко»."
        ),
        "builds": ["27263398", "27430232"],
        "preview": "preview.png",
        "files": [
            "SenkoTextureMod/SenkoFam_2_P.pak",
            "SenkoTextureMod/SenkoFam_2_P.ucas",
            "SenkoTextureMod/SenkoFam_2_P.utoc",
        ],
        "big": True,
    },
    {
        "id": "senko_names",
        "name": "Имена Сенко",
        "version": "1.0.1",
        "author": "Senko / fix: cherebuhh",
        "category": "Текст",
        "description": "Переименовывает Femme / Femme Soule в Сенко в диалогах, предметах, правилах и титрах.",
        "details": (
            "Исправленная под 1.0.2 версия SenkoNameMod: только ассеты, не менявшиеся "
            "в патче, без устаревших скриптов и UI-текста.\n\n"
            "В UI-подписях осталось оригинальное «Femme»."
        ),
        "builds": ["27430232"],
        "preview": "preview.png",
        "files": [
            "SenkoNameMod/SenkoNames_P.pak",
            "SenkoNameMod/SenkoNames_P.ucas",
            "SenkoNameMod/SenkoNames_P.utoc",
        ],
        "big": False,
    },
    {
        "id": "senko_scenes",
        "name": "Сцены Сенко",
        "version": "1.0",
        "author": "Senko",
        "category": "Видео",
        "description": "Видео-вставки Сенко (SenkoSceneMod, ~633 МБ).",
        "details": (
            "Видео-вставки Сенко (SenkoSceneMod).\n\n"
            "Ставится в Content\\Paks\\SenkoSceneMod, скачивается из релиза (~633 МБ)."
        ),
        "builds": ["27263398", "27430232"],
        "preview": "preview.png",
        "files": [
            "SenkoSceneMod/SenkoScenes_P.pak",
            "SenkoSceneMod/SenkoScenes_P.ucas",
            "SenkoSceneMod/SenkoScenes_P.utoc",
        ],
        "big": True,
    },
]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="", help="URL релиза с ассетами <id>__<файл>")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    mods = []
    for m in MODS:
        files = []
        total = 0
        for rel in m["files"]:
            p = MODS_DIR / m["id"] / rel
            entry = {
                "src": rel,
                "dst": rel,
                "size": p.stat().st_size if p.is_file() else 0,
                "sha256": sha256(p) if p.is_file() else "",
            }
            if base:
                entry["url"] = f"{base}/{m['id']}__{p.name}"
            files.append(entry)
            total += entry["size"]
        mod = {k: v for k, v in m.items() if k not in ("files", "big")}
        mod["files"] = files
        mod["size"] = total
        mods.append(mod)

    catalog = {
        "schema": 1,
        "updated": "2026-12-18",
        "game": GAME,
        "mods": mods,
    }
    out = ROOT / "catalog.json"
    out.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size} bytes), {len(mods)} mods")
    for mod in mods:
        print(f"  {mod['id']:12s} {mod['size']/1048576:8.1f} MB  {len(mod['files'])} files  {mod['name']}")


if __name__ == "__main__":
    main()
