# -*- coding: utf-8 -*-
"""
影石自动归档助手 —— 插卡后手动运行，一次性跑完即退出（不常驻后台）

  运行 → 只从 E:\\DCIM\\Camera01 复制 MP4（LRV 一律不碰）到「上传」
       → 调用 CodecFoundry 自身 CLI 压缩到「压缩」
       → 在「自动上传」建立硬链接（与「压缩」同一份数据，不占额外空间）
       → 确认「自动上传」落地后，删掉「上传」的原始和「压缩」的中间件，
          只留「自动上传」给网盘客户端上传 → 程序退出

设计要点：
  1. 纯 Python 标准库，无需 pip 安装依赖。
  2. 压缩用本机 CodecFoundry.exe --cli，编码核心、校验、报告全部由软件自己完成。
  3. 「自动上传」用 NTFS 硬链接指向「压缩」里的文件：两个路径、一份数据，零额外占用。
  4. 只认 .mp4；影石的 .LRV 低清预览文件自动排除。
  5. 一次性运行，跑完退出；不检测盘符插拔、不常驻、不轮询。
  6. 权限监控：压缩成功且「自动上传」确认落地才删原始，失败一律保留，绝不丢素材。
"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# ============================ 配置 ============================
ROOT = Path(r"D:\影石360")
CARD_DIR = Path(r"E:\DCIM\Camera01")      # TF 卡上影石视频的固定位置
UPLOAD_DIR = ROOT / "上传"
COMPRESS_DIR = ROOT / "压缩"
STAGING_DIR = ROOT / "自动上传"
TOOL_DIR = ROOT / "_自动化工具"
TEMP_DIR = TOOL_DIR / "temp"
LOG_FILE = TOOL_DIR / "run.log"
STATE_FILE = TOOL_DIR / "state.json"

CODECFOUNDRY = Path(r"D:\software\CodecFoundry\CodecFoundry.exe")
CF_OUT_DIR = TEMP_DIR / "codecfoundry_out"   # 软件先写这里，确认完成后才放进「压缩」

VIDEO_EXTS = {".mp4"}                       # 只认 MP4，LRV 等一概不碰

# AV1 参数：对齐 CodecFoundry settings.json（cq_av1 28.405 / preset p7 / lookahead 30 / fullres）
AV1_PRESET = "p7"
AV1_CQ = "28.405"
AV1_LOOKAHEAD = "30"
AV1_MULTIPASS = "fullres"
# ==============================================================


def log(msg: str) -> None:
    """同时输出到窗口和 run.log，日志超过 2MB 自动轮转。"""
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
            LOG_FILE.replace(LOG_FILE.with_name("run.old.log"))
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def fmt_duration(seconds: float) -> str:
    """把秒数格式化成易读的时长，用于末尾总结。"""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} 小时 {m:02d} 分 {s:02d} 秒"
    if m:
        return f"{m} 分 {s:02d} 秒"
    return f"{s} 秒"


def ensure_dirs() -> None:
    for d in (UPLOAD_DIR, COMPRESS_DIR, STAGING_DIR, TOOL_DIR, TEMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("processed", [])
                return data
        except Exception:
            pass
    return {"processed": []}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log(f"状态保存失败：{e}")


def scan_card_videos() -> list:
    """只扫 E:\\DCIM\\Camera01 这一层目录下的 .mp4（大小写都认），LRV 不会命中。"""
    if not CARD_DIR.exists():
        return None
    found = []
    try:
        for p in CARD_DIR.iterdir():
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
                found.append(p)
    except Exception as e:
        log(f"读取 {CARD_DIR} 失败：{e}")
        return []
    return sorted(found)


def copy_with_progress(src: Path, dst: Path) -> None:
    """分块复制，在屏幕上实时显示百分比、速度和剩余时间（日志里只记开始/完成）。"""
    total = src.stat().st_size
    copied = 0
    start = time.time()
    last = 0.0
    chunk = 8 * 1024 * 1024  # 8 MB
    with src.open("rb") as fsrc, dst.open("wb") as fdst:
        while True:
            buf = fsrc.read(chunk)
            if not buf:
                break
            fdst.write(buf)
            copied += len(buf)
            now = time.time()
            if now - last >= 1.0 or copied == total:
                pct = copied / total * 100 if total else 100
                speed = copied / (now - start) / 1024 ** 2 if now > start else 0
                eta = (total - copied) / (copied / (now - start)) if copied else 0
                eta_m, eta_s = int(eta // 60), int(eta % 60)
                line = (
                    f"\r  {pct:5.1f}%  {copied/1024**3:.2f}/{total/1024**3:.2f} GB  "
                    f"{speed:.0f} MB/s  剩余 {eta_m:02d}:{eta_s:02d}   "
                )
                try:
                    print(line, end="", flush=True)
                except Exception:
                    pass
                last = now
    try:
        print(flush=True)  # 进度行结束后换行
    except Exception:
        pass
    shutil.copystat(src, dst)


def copy_from_card() -> list:
    """把卡里的 MP4 复制进「上传」，返回本次新复制的文件列表。"""
    log(f"扫描 TF 卡：{CARD_DIR}")
    if not CARD_DIR.exists():
        log(f"找不到 TF 卡目录：{CARD_DIR}")
        log("请确认：卡已插好、盘符是 E:、且 DCIM\\Camera01 文件夹存在")
        return []
    videos = scan_card_videos()
    if not videos:
        log("卡里没有找到 MP4 文件（LRV 预览文件不会被处理）")
        return []
    log(f"找到 {len(videos)} 个 MP4 文件")
    new_files = []
    for src in videos:
        dst = UPLOAD_DIR / src.name
        try:
            if dst.exists() and dst.stat().st_size == src.stat().st_size:
                log(f"跳过（上传文件夹已有同尺寸文件）：{src.name}")
                continue
            log(f"复制：{src.name}")
            copy_with_progress(src, dst)
            new_files.append(dst)
        except Exception as e:
            log(f"复制失败 {src.name}：{e}")
    log(f"复制结束，本次新增 {len(new_files)} 个文件")
    return new_files


def file_key(p: Path) -> str:
    st = p.stat()
    return f"{p.name}|{st.st_size}|{st.st_mtime_ns}"


def wait_file_stable(path: Path, rounds: int = 3, interval: int = 3, timeout: int = 7200) -> bool:
    """等输出文件出现且连续 N 次大小不变。"""
    deadline = time.time() + timeout
    last_size = None
    hits = 0
    while time.time() < deadline:
        try:
            if path.exists() and path.stat().st_size > 0:
                size = path.stat().st_size
                if size == last_size:
                    hits += 1
                    if hits >= rounds:
                        return True
                else:
                    last_size = size
                    hits = 1
            else:
                last_size, hits = None, 0
        except OSError:
            pass
        time.sleep(interval)
    return False


def make_hardlink(src: Path, dst: Path) -> bool:
    """
    在「自动上传」建立指向「压缩」文件的硬链接：
    两个路径指向同一份数据，不额外占用磁盘空间。
    若文件系统不支持，退回复制并明确记录。
    """
    try:
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        os.link(src, dst)
        return True
    except OSError as e:
        log(f"硬链接不可用（{e}），退回复制：{dst.name}")
        try:
            shutil.copy2(src, dst)
            return True
        except Exception as e2:
            log(f"复制也失败：{e2}")
            return False


def cleanup_sources(src: Path, final_out: Path, staged: Path) -> None:
    """
    压缩成功、「自动上传」已经拿到文件后才执行。
    只删「上传」里的原始素材和「压缩」里的真实数据；staged 那份硬链接留下给网盘传。
    用彻底删除（unlink）而非回收站，否则空间不会释放，磁盘依旧会满。
    """
    freed = 0
    for p, label in ((src, "上传"), (final_out, "压缩")):
        try:
            if p.exists():
                # 安全护栏：绝不删「自动上传」里那份，也不碰目录外文件
                if p.resolve() == staged.resolve():
                    log(f"清理跳过：{label} 与自动上传指向同一路径")
                    continue
                freed += p.stat().st_size
                p.unlink()
                log(f"已清理「{label}」：{p.name}")
        except Exception as e:
            log(f"清理「{label}」失败 {p.name}：{e}")
    log(f"本次释放空间约 {freed / 1024 ** 3:.2f} GB（「自动上传」保留一份供网盘上传）")


def compress_video(src: Path, state: dict) -> None:
    """调用 CodecFoundry 自身 CLI 压缩，完成后在「自动上传」建硬链接。"""
    key = file_key(src)
    if key in state["processed"]:
        log(f"跳过（已处理过）：{src.name}")
        # 下一轮插同一张卡会把原始再复制一遍；这里顺手清掉，避免「上传」反复堆积
        staged = STAGING_DIR / (src.stem + ".mp4")
        if staged.exists() and src.exists():
            try:
                freed = src.stat().st_size
                src.unlink()
                log(f"已清理重复复制的原始：{src.name}（释放 {freed/1024**3:.2f} GB）")
            except Exception as e:
                log(f"清理重复复制失败 {src.name}：{e}")
        return

    out_name = src.stem + ".mp4"
    final_out = COMPRESS_DIR / out_name
    if final_out.exists():
        log(f"「压缩」里已有同名文件，跳过：{out_name}")
        state["processed"].append(key)
        save_state(state)
        return

    CF_OUT_DIR.mkdir(parents=True, exist_ok=True)
    cf_out = CF_OUT_DIR / out_name
    if cf_out.exists():
        try:
            cf_out.unlink()
        except Exception:
            pass

    cmd = [
        str(CODECFOUNDRY), "--cli", str(src),
        "--codec", "av1",
        "--cq", AV1_CQ,
        "--preset", AV1_PRESET,
        "--lookahead", AV1_LOOKAHEAD,
        "--multipass", AV1_MULTIPASS,
        "--container", "mp4",
        "--output-dir", str(CF_OUT_DIR),
        "--non-strict-validation",
    ]

    log(f"开始压缩（CodecFoundry CLI）：{src.name}")
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        kept = []
        for raw in proc.stdout:
            line = raw.decode("gbk", errors="replace").rstrip()
            if not line:
                continue
            kept.append(line)
            if len(kept) > 60:
                kept.pop(0)
            # 只把关键行和进度行打到窗口，逐帧细节不刷屏
            if ("[进度]" in line or "[开始]" in line or "[校验]" in line
                    or "压缩报告" in line or "汇总" in line or "[警告]" in line):
                if "[进度]" in line:
                    # 精简软件原始行：去掉 GPU/CPU 编号等冗长前缀，原地刷新
                    import re as _re
                    tm = _re.search(r"时间\s+(\S+)", line)
                    sp = _re.search(r"speed\s+(\S+)", line)
                    retry = "（择优重试）" if "择优" in line else ""
                    short = f"压缩中{retry}  已处理 {tm.group(1) if tm else '?'}  速度 {sp.group(1) if sp else '?'}  "
                    try:
                        print("\r  " + short, end="", flush=True)
                    except Exception:
                        pass
                else:
                    try:
                        print(flush=True)
                        print("  " + line, flush=True)
                    except Exception:
                        pass
        proc.wait(timeout=7200)
        output = "\n".join(kept)
    except subprocess.TimeoutExpired:
        log(f"压缩超时：{src.name}")
        return
    except Exception as e:
        log(f"CodecFoundry 启动失败 {src.name}：{e}")
        return

    if proc.returncode != 0:
        log(f"CodecFoundry 返回 {proc.returncode}：{output[-800:]}")
        return

    if not wait_file_stable(cf_out):
        log(f"未找到稳定的压缩输出：{out_name}")
        return

    try:
        shutil.copy2(cf_out, final_out)   # 「压缩」里这份是真实数据
        cf_out.unlink()
    except Exception as e:
        log(f"写入「压缩」失败 {out_name}：{e}")
        return

    if not make_hardlink(final_out, STAGING_DIR / out_name):
        log(f"「自动上传」未生成：{out_name}")
        return

    # 确认「自动上传」那份确实存在且非空，才允许清理原始素材
    staged = STAGING_DIR / out_name
    if not (staged.exists() and staged.stat().st_size > 0):
        log(f"「自动上传」未落地或为空，保留原始素材不清理：{out_name}")
        return

    state["processed"].append(key)
    save_state(state)
    src_gb = src.stat().st_size / 1024 ** 3
    out_gb = final_out.stat().st_size / 1024 ** 3
    log(f"压缩完成：{src.name}（{src_gb:.2f} GB → {out_gb:.2f} GB）")
    log(f"已硬链接到「自动上传」：{out_name}（不额外占空间，等客户端上传）")

    # 网盘读的是「自动上传」那份，删掉原始和中间件不影响上传，且立即释放空间
    cleanup_sources(src, final_out, staged)


def main() -> None:
    t_start = time.time()
    ensure_dirs()
    log("=" * 70)
    log("影石自动归档助手（一次性运行，跑完退出）")
    log(f"TF 卡目录：{CARD_DIR}（只处理 MP4，跳过 LRV）")
    log(f"上传：{UPLOAD_DIR}")
    log(f"压缩：{COMPRESS_DIR}")
    log(f"自动上传：{STAGING_DIR}  ← 百度网盘「自动备份」选这个文件夹，硬链接不占额外空间")
    log(f"压缩方式：CodecFoundry CLI / AV1 / preset {AV1_PRESET} / CQ {AV1_CQ}")
    log("=" * 70)

    if not CODECFOUNDRY.exists():
        log(f"错误：找不到 CodecFoundry：{CODECFOUNDRY}")
        log("流程中止。")
        log(f"本次耗时：{fmt_duration(time.time() - t_start)}")
        return

    t_copy = time.time()
    new_files = copy_from_card()
    copy_secs = time.time() - t_copy

    if not new_files:
        log("没有新文件需要处理，流程结束。")
        log("=" * 70)
        log("本次耗时统计：")
        log(f"  复制：{fmt_duration(copy_secs)}（没有新文件）")
        log("  压缩：0 秒（没有新文件）")
        log(f"  合计：{fmt_duration(time.time() - t_start)}")
        log("=" * 70)
        return

    state = load_state()
    t_compress = time.time()
    for f in new_files:
        compress_video(f, state)
    compress_secs = time.time() - t_compress

    log("=" * 70)
    log(f"本次流程结束，共处理 {len(new_files)} 个文件。程序即将退出。")
    log("本次耗时统计：")
    log(f"  复制（含扫描）：{fmt_duration(copy_secs)}")
    log(f"  压缩（含硬链接）：{fmt_duration(compress_secs)}")
    log(f"  合计：{fmt_duration(time.time() - t_start)}")
    log("=" * 70)


if __name__ == "__main__":
    main()
