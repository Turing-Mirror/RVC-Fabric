"""Standalone A100/H100 BF16 Trainer + EMA + BN Recalibration + Optional DISPATCH KD for NearField v7."""
from __future__ import annotations

import argparse
import copy
import json
import math
import shutil
import time
from pathlib import Path
import typing as tp

import torch
import torch.nn as nn
from torch.utils.data import DataLoader

from nearfield_data_v6 import build_rir_bank_v6
from nearfield_data_v7 import NearFieldV7Config, NearFieldV7Dataset, build_rir_bank_v7
from nearfield_losses_v6 import ROLE_DRY, ROLE_NEAR_NOISE, ROLE_NEAR_RIR, ROLE_OVERLAP
from nearfield_losses_v7 import DispatchPatchKDLoss, NearFieldV7Loss
from nearfield_models_v7 import ARCH_PRESETS_V7, build_model_v7, clone_model_v7, export_streaming_onnx_v7


class ModelEMA:
    def __init__(self, model: nn.Module, decay: float = 0.996):
        self.decay = float(decay)
        self.ema = clone_model_v7(model).to(next(model.parameters()).device).eval()
        for p in self.ema.parameters():
            p.requires_grad_(False)
        self.updates = 0

    @torch.no_grad()
    def update(self, model: nn.Module) -> None:
        self.updates += 1
        d = min(self.decay, (1.0 + self.updates) / (10.0 + self.updates))
        msd = model.state_dict()
        for k, v in self.ema.state_dict().items():
            if v.dtype.is_floating_point:
                v.mul_(d).add_(msd[k].detach().to(v.dtype), alpha=1.0 - d)
            else:
                v.copy_(msd[k])


@torch.no_grad()
def recalibrate_bn(model: nn.Module, loader: DataLoader, device: torch.device, max_batches: int = 16) -> None:
    """Refresh BatchNorm running stats on real batches so Folded-BN matches EMA weights cleanly."""
    if max_batches <= 0:
        return
    bn_mods = [m for m in model.modules() if isinstance(m, nn.BatchNorm1d)]
    if not bn_mods:
        return
    for m in bn_mods:
        m.reset_running_stats()
        m.momentum = None  # exact cumulative moving average
    model.train()
    for i, batch in enumerate(loader):
        if i >= max_batches:
            break
        noisy = batch[0].to(device, non_blocking=True)
        with torch.amp.autocast("cuda", dtype=torch.bfloat16):
            model(noisy)
    model.eval()
    for m in bn_mods:
        m.momentum = 0.1


def build_lr_schedule(optimizer: torch.optim.Optimizer, total_steps: int, warmup_steps: int, min_lr_ratio: float = 0.02):
    def lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(max(1, warmup_steps))
        prog = float(step - warmup_steps) / float(max(1, total_steps - warmup_steps))
        prog = min(max(prog, 0.0), 1.0)
        return min_lr_ratio + 0.5 * (1.0 - min_lr_ratio) * (1.0 + math.cos(math.pi * prog))
    return torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", required=True, choices=sorted(ARCH_PRESETS_V7.keys()))
    ap.add_argument("--arch-overrides", default="{}")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--stage", type=int, default=1, choices=[1, 2])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--drive-backup-dir", default="")
    ap.add_argument("--data-root", default="/content/data")
    ap.add_argument("--rir-train", default="/content/data/rir_train_v6.npz")
    ap.add_argument("--rir-valid", default="/content/data/rir_valid_v6.npz")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--train-samples", type=int, default=8192)
    ap.add_argument("--valid-samples", type=int, default=512)
    ap.add_argument("--segment", type=int, default=131072)
    ap.add_argument("--lr", type=float, default=1.4e-3)
    ap.add_argument("--weight-decay", type=float, default=1e-4)
    ap.add_argument("--warmup-epochs", type=float, default=1.5)
    ap.add_argument("--grad-clip", type=float, default=2.0)
    ap.add_argument("--ema-decay", type=float, default=0.996)
    ap.add_argument("--num-workers", type=int, default=6)
    ap.add_argument("--export-every", type=int, default=5)
    ap.add_argument("--recal-bn-batches", type=int, default=16)
    ap.add_argument("--resume", default="")
    ap.add_argument("--finetune", action="store_true")
    ap.add_argument("--loss-overrides", default="{}")
    ap.add_argument("--cfg-overrides", default="{}")
    # Optional owned commercial teacher DISPATCH selective patch distillation
    ap.add_argument("--teacher-arch", default="")
    ap.add_argument("--teacher-ckpt", default="")
    ap.add_argument("--kd-weight", type=float, default=0.22)
    ap.add_argument("--kd-end-weight", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    out_dir = Path(args.out_dir) / args.run_name
    out_dir.mkdir(parents=True, exist_ok=True)
    drive_dir = Path(args.drive_backup_dir) / args.run_name if args.drive_backup_dir else None
    if drive_dir:
        drive_dir.mkdir(parents=True, exist_ok=True)

    data_root = Path(args.data_root)
    slr28_dir = data_root / "slr28_real_rir"
    real_rir_dirs = [str(slr28_dir)] if slr28_dir.exists() else None
    if not Path(args.rir_train).exists():
        fn = build_rir_bank_v7 if "v7" in Path(args.rir_train).name else build_rir_bank_v6
        fn(args.rir_train, n_near=800, n_med=2000, n_far=2400, seed=101, real_rir_dirs=real_rir_dirs)
    if not Path(args.rir_valid).exists():
        fn = build_rir_bank_v7 if "v7" in Path(args.rir_valid).name else build_rir_bank_v6
        fn(args.rir_valid, n_near=120, n_med=240, n_far=320, seed=202, real_rir_dirs=None)

    # STRICTLY studio-clean commercial corpora ONLY (zero fleurs_ja_train!)
    speech_dirs = [
        str(data_root / "aishell3"),
        str(data_root / "vctk"),
        str(data_root / "librittsr"),
    ]
    speech_dirs = [d for d in speech_dirs if Path(d).exists()]
    noise_dirs = [
        str(data_root / "musan_noise"),
        str(data_root / "dns_freesound"),
    ]
    noise_dirs = [d for d in noise_dirs if Path(d).exists()]
    print(f"[v7 data] stage={args.stage} speech_dirs={speech_dirs} noise_dirs={noise_dirs}", flush=True)

    cfg = NearFieldV7Config.for_stage(args.stage, segment=args.segment)
    for k, v in json.loads(args.cfg_overrides).items():
        setattr(cfg, k, v)

    train_ds = NearFieldV7Dataset(speech_dirs, noise_dirs, args.rir_train, cfg, length=args.train_samples, mode="train", seed=args.seed)
    valid_ds = NearFieldV7Dataset(speech_dirs, noise_dirs, args.rir_valid, cfg, length=args.valid_samples, mode="valid", seed=args.seed + 999)

    train_loader = DataLoader(
        train_ds, batch_size=args.batch_size, shuffle=False,
        num_workers=args.num_workers, pin_memory=True, drop_last=True,
        persistent_workers=(args.num_workers > 0), prefetch_factor=2 if args.num_workers > 0 else None,
    )
    valid_loader = DataLoader(
        valid_ds, batch_size=args.batch_size, shuffle=False,
        num_workers=max(1, args.num_workers // 2), pin_memory=True, drop_last=False,
    )

    arch_ov = json.loads(args.arch_overrides)
    model = build_model_v7(args.arch, **arch_ov).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"[v7 model] arch={args.arch} overrides={arch_ov} params={n_params:,}", flush=True)

    # Optional owned commercial teacher for DISPATCH selective patch distillation
    teacher = None
    kd_crit = None
    if args.teacher_arch and args.teacher_ckpt and Path(args.teacher_ckpt).exists():
        teacher = build_model_v7(args.teacher_arch).to(device).eval()
        t_ck = torch.load(args.teacher_ckpt, map_location="cpu", weights_only=False)
        teacher.load_state_dict(t_ck.get("ema", t_ck.get("model", t_ck)), strict=True)
        for p in teacher.parameters():
            p.requires_grad_(False)
        recalibrate_bn(teacher, train_loader, device, max_batches=12)
        teacher.eval()
        kd_crit = DispatchPatchKDLoss().to(device)
        print(f"[v7 KD] Loaded commercial teacher {args.teacher_arch} from {args.teacher_ckpt} (w={args.kd_weight}->{args.kd_end_weight})", flush=True)

    loss_defaults = dict(
        med_target_db=48.0 if args.stage == 1 else 52.0,
        far_target_db=58.0,
        w_transition=0.0 if args.stage == 1 else 0.16,
    )
    loss_defaults.update(json.loads(args.loss_overrides))
    criterion = NearFieldV7Loss(**loss_defaults).to(device)

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, betas=(0.9, 0.98), weight_decay=args.weight_decay)
    steps_per_epoch = len(train_loader)
    total_steps = args.epochs * steps_per_epoch
    warmup_steps = int(args.warmup_epochs * steps_per_epoch)
    scheduler = build_lr_schedule(optimizer, total_steps, warmup_steps, min_lr_ratio=0.02)
    ema = ModelEMA(model, decay=args.ema_decay)

    start_epoch = 1
    best_val = 1e9
    if args.resume and Path(args.resume).exists():
        ck = torch.load(args.resume, map_location="cpu", weights_only=False)
        sd = ck.get("ema", ck.get("model", ck)) if args.finetune else ck.get("model", ck)
        model.load_state_dict(sd, strict=True)
        ema.ema.load_state_dict(ck.get("ema", sd), strict=True)
        if not args.finetune:
            if "optimizer" in ck:
                optimizer.load_state_dict(ck["optimizer"])
            if "scheduler" in ck:
                scheduler.load_state_dict(ck["scheduler"])
            start_epoch = int(ck.get("epoch", 0)) + 1
            best_val = float(ck.get("best_val", 1e9))
            ema.updates = int(ck.get("ema_updates", 0))
            print(f"[v7 resume] Resumed {args.resume} at epoch {start_epoch}, best_val={best_val:.4f}", flush=True)
        else:
            print(f"[v7 finetune] Loaded weights from {args.resume} with fresh optimizer/schedule", flush=True)

    meta = {
        "run_name": args.run_name, "stage": args.stage, "arch": args.arch,
        "arch_overrides": arch_ov, "params": n_params, "loss": loss_defaults,
        "cfg": cfg.__dict__, "epochs": args.epochs, "batch_size": args.batch_size, "lr": args.lr,
        "teacher_arch": args.teacher_arch, "teacher_ckpt": args.teacher_ckpt,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    history = []

    def do_export(src_model: nn.Module, tag: str) -> None:
        m_copy = clone_model_v7(src_model).to(device)
        recalibrate_bn(m_copy, train_loader, device, max_batches=args.recal_bn_batches)
        onnx_p = out_dir / f"{args.run_name}_{tag}.onnx"
        info = export_streaming_onnx_v7(m_copy.to("cpu").eval(), str(onnx_p), opset=17, simplify=True, verify_stream=True)
        print(f"  [export] {onnx_p.name} | {info}", flush=True)
        if drive_dir:
            shutil.copy2(onnx_p, drive_dir / onnx_p.name)

    global_step = (start_epoch - 1) * steps_per_epoch
    for epoch in range(start_epoch, args.epochs + 1):
        t0 = time.perf_counter()
        model.train()
        tr_sums: tp.Dict[str, float] = {}
        tr_cnts: tp.Dict[str, int] = {}

        for step, (noisy, clean, role, onset_mask, trans_tgt_db) in enumerate(train_loader, 1):
            global_step += 1
            noisy = noisy.to(device, non_blocking=True)
            clean = clean.to(device, non_blocking=True)
            role = role.to(device, non_blocking=True)
            onset_mask = onset_mask.to(device, non_blocking=True)
            trans_tgt_db = trans_tgt_db.to(device, non_blocking=True)

            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                wav_hat, _ = model(noisy)
            loss, stats = criterion(wav_hat, clean, noisy, role, onset_mask, trans_tgt_db)

            if teacher is not None and kd_crit is not None:
                prog = min(1.0, float(global_step) / float(max(1, total_steps)))
                w_kd = args.kd_weight + (args.kd_end_weight - args.kd_weight) * prog
                if w_kd > 1e-5:
                    m_pres = (role == ROLE_OVERLAP) | (role == ROLE_NEAR_NOISE) | (role == ROLE_NEAR_RIR)
                    if m_pres.any():
                        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
                            wav_t, _ = teacher(noisy[m_pres])
                        with torch.amp.autocast("cuda", enabled=False):
                            l_kd = kd_crit(wav_hat[m_pres].float(), wav_t.float(), clean[m_pres].float()).mean()
                        loss = loss + w_kd * l_kd
                        stats["kd"] = float(l_kd.detach())

            if not torch.isfinite(loss):
                print(f"  [WARN] non-finite loss at ep={epoch} step={step}, skipping", flush=True)
                continue
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), args.grad_clip)
            optimizer.step()
            scheduler.step()
            ema.update(model)

            for k, v in stats.items():
                tr_sums[k] = tr_sums.get(k, 0.0) + v
                tr_cnts[k] = tr_cnts.get(k, 0) + 1

            if step % 64 == 0 or step == steps_per_epoch:
                lr_now = optimizer.param_groups[0]["lr"]
                avg_t = tr_sums.get("total", 0.0) / max(1, tr_cnts.get("total", 1))
                avg_ov = tr_sums.get("overlap", 0.0) / max(1, tr_cnts.get("overlap", 1))
                avg_abs = tr_sums.get("absent", 0.0) / max(1, tr_cnts.get("absent", 1))
                avg_tr = tr_sums.get("trans", 0.0) / max(1, tr_cnts.get("trans", 1))
                print(
                    f"  ep {epoch:02d}/{args.epochs} step {step:03d}/{steps_per_epoch} | "
                    f"lr={lr_now:.2e} tot={avg_t:.4f} ov={avg_ov:.4f} abs={avg_abs:.4f} tr={avg_tr:.4f}",
                    flush=True,
                )

        # Validation on EMA weights
        ema.ema.eval()
        va_sums: tp.Dict[str, float] = {}
        va_cnts: tp.Dict[str, int] = {}
        with torch.no_grad():
            for noisy, clean, role, onset_mask, trans_tgt_db in valid_loader:
                noisy = noisy.to(device, non_blocking=True)
                clean = clean.to(device, non_blocking=True)
                role = role.to(device, non_blocking=True)
                onset_mask = onset_mask.to(device, non_blocking=True)
                trans_tgt_db = trans_tgt_db.to(device, non_blocking=True)
                with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                    wav_hat, _ = ema.ema(noisy)
                _, stats = criterion(wav_hat, clean, noisy, role, onset_mask, trans_tgt_db)
                for k, v in stats.items():
                    va_sums[k] = va_sums.get(k, 0.0) + v
                    va_cnts[k] = va_cnts.get(k, 0) + 1

        dt = time.perf_counter() - t0
        tr_avg = {k: round(tr_sums[k] / max(1, tr_cnts[k]), 4) for k in tr_sums}
        va_avg = {k: round(va_sums[k] / max(1, va_cnts[k]), 4) for k in va_sums}
        val_tot = va_avg.get("total", 1e9)
        print(
            f"[EP {epoch:02d}/{args.epochs}] {dt:.1f}s | "
            f"TR tot={tr_avg.get('total',0):.4f} (dry={tr_avg.get('dry',0):.3f} ov={tr_avg.get('overlap',0):.3f} "
            f"oth={tr_avg.get('other',0):.3f} abs={tr_avg.get('absent',0):.3f} tr={tr_avg.get('trans',0):.3f}) | "
            f"VA tot={val_tot:.4f} (dry={va_avg.get('dry',0):.3f} ov={va_avg.get('overlap',0):.3f} "
            f"oth={va_avg.get('other',0):.3f} abs={va_avg.get('absent',0):.3f} tr={va_avg.get('trans',0):.3f})",
            flush=True,
        )
        history.append({"epoch": epoch, "sec": round(dt, 1), "train": tr_avg, "valid": va_avg})
        (out_dir / "history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")

        ckpt = {
            "epoch": epoch, "stage": args.stage, "arch": args.arch, "arch_overrides": arch_ov,
            "model": model.state_dict(), "ema": ema.ema.state_dict(), "ema_updates": ema.updates,
            "optimizer": optimizer.state_dict(), "scheduler": scheduler.state_dict(),
            "best_val": min(best_val, val_tot),
        }
        torch.save(ckpt, out_dir / "latest.pt")
        if val_tot < best_val:
            best_val = val_tot
            torch.save(ckpt, out_dir / "best.pt")
            if drive_dir:
                shutil.copy2(out_dir / "best.pt", drive_dir / "best.pt")

        if (epoch % args.export_every == 0) or (epoch == args.epochs):
            torch.save(ckpt, out_dir / f"ep{epoch:02d}.pt")
            do_export(ema.ema, f"e{epoch:02d}_ema")
            if drive_dir:
                shutil.copy2(out_dir / "latest.pt", drive_dir / "latest.pt")
                shutil.copy2(out_dir / "history.json", drive_dir / "history.json")

    best_ck = torch.load(out_dir / "best.pt", map_location="cpu", weights_only=False)
    ema.ema.load_state_dict(best_ck["ema"])
    do_export(ema.ema, "best_ema")
    print(f"[DONE] Training complete for {args.run_name}! Best valid total={best_val:.4f}", flush=True)


if __name__ == "__main__":
    main()
