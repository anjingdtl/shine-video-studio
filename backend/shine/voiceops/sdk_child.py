"""One-shot SDK entrypoint, stdin JSON only. No database, HTTP server or approval API.

Standalone stdlib imports let different Python/Transformers environments execute
the same reviewed adapter without importing the FastAPI environment.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.metadata
import io
import json
import os
import re
import struct
import sys
import traceback
import wave
from pathlib import Path

METHODS = {
    "design": "generate_voice_design",
    "base": "generate_voice_clone",
    "asr": "transcribe",
    "align": "align",
    "separate": "separate_vocals",
    "embed": "extract_embeddings",
}
KEYS = {
    "generate_voice_design": {"text", "language", "instruct"},
    "generate_voice_clone": {"text", "language", "ref_audio", "ref_text"},
    "transcribe": {"audio", "language"},
    "align": {"audio", "text", "language"},
    "separate_vocals": {"audio_path", "output_vocals_path"},
    "extract_embeddings": {"audio_path", "windows"},
}
OPTIONAL_KEYS = {
    "transcribe": {"audio_path", "context"},
    "align": {"audio_path"},
    "separate_vocals": {"num_overlap"},
    "extract_embeddings": {"master_path", "sample_rate", "delay_samples"},
}
SUPPORTED_MV_LANGUAGES = frozenset(
    {
        "Chinese",
        "English",
        "Cantonese",
        "French",
        "German",
        "Italian",
        "Japanese",
        "Korean",
        "Portuguese",
        "Russian",
        "Spanish",
    }
)
#: The optional ``execution`` block is an explicit runtime choice (device, dtype, CPU threads).
#: Anything else in it - a path, a URL, a module name, an interpreter flag - is refused here.
EXECUTION_KEYS = frozenset({"device", "dtype", "cpu_threads"})
EXECUTION_DEVICES = frozenset({"cpu", "cuda:0"})
EXECUTION_DTYPES = frozenset({"float32", "bfloat16", "float16"})


def verify_execution(execution):
    """Validate the optional execution block; ``None`` keeps the legacy CUDA/BF16 contract."""
    if execution is None:
        return {}
    if not isinstance(execution, dict) or not set(execution) <= EXECUTION_KEYS:
        raise ValueError("SDK_EXECUTION_CONTRACT_INVALID")
    device = str(execution.get("device") or "")
    if device not in EXECUTION_DEVICES:
        raise ValueError("SDK_EXECUTION_CONTRACT_INVALID")
    dtype = execution.get("dtype")
    if dtype is not None and dtype not in EXECUTION_DTYPES:
        raise ValueError("SDK_EXECUTION_CONTRACT_INVALID")
    threads = execution.get("cpu_threads")
    if threads is not None and (type(threads) is not int or not 1 <= threads <= 64):
        raise ValueError("SDK_EXECUTION_CONTRACT_INVALID")
    return dict(execution)


def verify_request(body):
    role, method = body["role"], body["method"]
    execution = verify_execution(body.get("execution"))
    if METHODS.get(role) != method:
        raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
    kw = body["kwargs"]
    if role in {"design", "base"} or (execution == {} and role in {"asr", "align"}):
        # The voice-design / voice-clone / review callers keep their original strict contract.
        if set(kw) != KEYS[method]:
            raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
        if kw["language"] != "Chinese":
            raise ValueError("SDK_LANGUAGE_CONTRACT_INVALID")
    elif method in {"transcribe", "align"}:
        # The MV analysis caller reads its chunk from a file and names the song language.
        allowed = KEYS[method] | OPTIONAL_KEYS.get(method, set())
        if not set(kw) <= allowed:
            raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
        if "audio_path" not in kw:
            raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
        if kw.get("language") not in SUPPORTED_MV_LANGUAGES:
            raise ValueError("SDK_LANGUAGE_CONTRACT_INVALID")
        if method == "align" and "text" not in kw:
            raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
    else:
        if execution == {}:
            raise ValueError("SDK_EXECUTION_CONTRACT_INVALID")
        if not set(kw) <= KEYS[method] | OPTIONAL_KEYS.get(method, set()) or not KEYS[method] <= set(kw):
            raise ValueError("SDK_ROLE_METHOD_CONTRACT_INVALID")
    for value in kw.values():
        if isinstance(value, str) and len(value) > 8000:
            raise ValueError("SDK_TEXT_TOO_LARGE")
    versions = body["versions"]
    if role in {"design", "base"}:
        req_pkgs = {"qwen-tts", "torch", "transformers"}
    elif role in {"asr", "align"}:
        req_pkgs = {"qwen-asr", "torch", "transformers"}
    elif role == "separate":
        req_pkgs = {"torch"}
    else:
        req_pkgs = {"torch"}
    if not req_pkgs.issubset(versions):
        raise ValueError("SDK_VERSIONS_INCOMPLETE")
    for name, version in {**versions, **body["package"].get("runtime_versions", {})}.items():
        if versions.get(name) != version or importlib.metadata.version(name) != version:
            raise ValueError("SDK_VERSION_NOT_PINNED_OR_CHANGED")
    root = Path(body["root"]).resolve()
    for entry in body["package"]["files"]:
        path = (root / entry["relative_path"]).resolve()
        if not path.is_relative_to(root) or path.stat().st_size != entry["size"]:
            raise ValueError("LOCAL_MODEL_FILE_CHANGED")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError("LOCAL_MODEL_HASH_CHANGED")
    return role, method, root


def _read_wav_mono_bounded(audio_path: str, *, max_seconds: float = 120.0):
    import numpy as np
    import soundfile as sf

    path = Path(audio_path).resolve()
    if not path.is_file():
        raise ValueError("SDK_AUDIO_PATH_MISSING")
    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    if not 8000 <= int(rate) <= 192000 or data.shape[0] <= 0 or data.shape[0] > int(rate * max_seconds):
        raise ValueError("SDK_REFERENCE_AUDIO_CONTRACT_INVALID")
    mono = data.mean(axis=1).astype(np.float32)
    if not np.isfinite(mono).all():
        raise ValueError("SDK_REFERENCE_AUDIO_CONTRACT_INVALID")
    return mono, int(rate)


def measure_separation_delay(mix_mono, vocals_mono, sample_rate: int) -> dict:
    """Lag of the separated vocals against the input mix, from envelope cross-correlation.

    The separator writes its estimate back at the sample positions it read, so the expected
    lag is zero - this measures it instead of assuming it.  The sign convention is the one
    the sample mapping uses: positive means the derived audio lags the master, i.e.
    ``derived[n]`` carries master sample ``n - delay``.  ``confidence`` is the correlation
    peak's z-score against the rest of the lag range, not a probability.
    """
    import numpy as np

    hop = 256
    n = min(len(mix_mono), len(vocals_mono)) // hop
    if n < 16 or sample_rate <= 0:
        return {"delay_samples": 0, "delay_ms": 0.0, "confidence": 0.0, "reliable": False, "method": "too_short"}

    def envelope(signal):
        frames = np.asarray(signal[: n * hop], dtype=np.float64).reshape(n, hop)
        energy = np.log1p(np.sqrt(np.mean(frames * frames, axis=1)) * 1000.0)
        return energy - energy.mean()

    a, b = envelope(mix_mono), envelope(vocals_mono)
    size = 1 << int(np.ceil(np.log2(2 * n)))
    spectra = np.conj(np.fft.rfft(a, size)) * np.fft.rfft(b, size)
    corr = np.fft.irfft(spectra, size)
    max_lag = max(1, int(sample_rate * 0.5 / hop))  # search +/- 0.5 s
    lags = np.concatenate([np.arange(0, max_lag + 1), np.arange(-max_lag, 0)])
    values = np.concatenate([corr[: max_lag + 1], corr[-max_lag:]])
    best = int(np.argmax(values))
    peak = float(values[best])
    spread = float(np.std(values)) or 1.0
    confidence = round((peak - float(np.mean(values))) / spread, 2)
    frame_lag = int(lags[best])
    refine = 0.0
    left = float(values[best - 1]) if best > 0 else peak
    right = float(values[best + 1]) if best + 1 < len(values) else peak
    denominator = left - 2.0 * peak + right
    if abs(denominator) > 1e-12 and abs(left - right) < abs(denominator):
        refine = 0.5 * (left - right) / denominator  # parabolic sub-frame interpolation
    delay_samples = int(round((frame_lag + refine) * hop))
    return {
        "delay_samples": delay_samples,
        "delay_ms": round(delay_samples * 1000.0 / sample_rate, 3),
        "confidence": confidence,
        "reliable": confidence >= 6.0,
        "method": "envelope_xcorr",
    }


def _execute_separate(root: Path, kwargs: dict, execution: dict, budget_mb=None):
    import numpy as np
    import soundfile as sf
    import torch
    import yaml
    from audio_separator.separator.uvr_lib_v5.roformer.mel_band_roformer import MelBandRoformer

    device = str(execution.get("device") or ("cuda:0" if torch.cuda.is_available() else "cpu"))
    if device.startswith("cuda"):
        if not torch.cuda.is_available():
            raise ValueError("VOICE_PHYSICAL_GPU_BUDGET_UNAVAILABLE")
        if budget_mb and torch.cuda.mem_get_info()[0] < budget_mb * 1024**2:
            raise ValueError("VOICE_PHYSICAL_GPU_BUDGET_UNAVAILABLE")
    cpu_threads = execution.get("cpu_threads")
    if device == "cpu" and isinstance(cpu_threads, int) and cpu_threads > 0:
        torch.set_num_threads(cpu_threads)

    in_path = Path(kwargs["audio_path"]).resolve()
    out_path = Path(kwargs["output_vocals_path"]).resolve()
    if not in_path.is_file():
        raise ValueError("SDK_AUDIO_PATH_MISSING")

    audio, sr = sf.read(str(in_path), dtype="float32", always_2d=True)
    if sr != 44100:
        import librosa

        audio = np.stack(
            [librosa.resample(audio[:, ch], orig_sr=sr, target_sr=44100) for ch in range(audio.shape[1])],
            axis=-1,
        ).astype(np.float32)
        sr = 44100
    if audio.shape[1] == 1:
        audio = np.repeat(audio, 2, axis=1)
    elif audio.shape[1] > 2:
        audio = audio[:, :2]

    ckpt_path = root / "vocals_mel_band_roformer.ckpt"
    yaml_path = root / "vocals_mel_band_roformer.yaml"
    cfg = yaml.load(yaml_path.read_text(encoding="utf-8"), Loader=yaml.FullLoader)
    mcfg = dict(cfg["model"])
    if device == "cpu":
        mcfg["flash_attn"] = False
    model = MelBandRoformer(**mcfg)
    state = torch.load(str(ckpt_path), map_location="cpu", weights_only=True)
    if isinstance(state, dict) and "state_dict" in state:
        state = state["state_dict"]
    model.load_state_dict(state, strict=True)
    # rotary-embedding-torch>=0.8 pre-allocates zero-filled cached_freqs(8192, dim) with
    # cached_freqs_seq_len=0, which audio-separator 0.49.1's rotary.py treats as a valid cache hit.
    for mod in model.modules():
        if hasattr(mod, "cache_if_possible"):
            mod.cache_if_possible = False
    model.eval().to(device)

    chunk_size = int(cfg["audio"]["chunk_size"])
    num_overlap = max(1, int(kwargs.get("num_overlap") or cfg.get("inference", {}).get("num_overlap", 1)))
    step = max(1, chunk_size // num_overlap)
    fade = chunk_size // 10 if num_overlap > 1 else 0
    n_samples = audio.shape[0]
    mix = torch.from_numpy(audio.T.copy()).float()
    pad_right = max(0, chunk_size - n_samples)
    if pad_right > 0:
        mix = torch.nn.functional.pad(mix, (0, pad_right))
    total = mix.shape[1]

    window = torch.ones(chunk_size, dtype=torch.float32)
    if fade > 0:
        ramp = torch.linspace(0.0, 1.0, fade)
        window[:fade] = ramp
        window[-fade:] = ramp.flip(0)

    out = torch.zeros_like(mix)
    weight = torch.zeros(total, dtype=torch.float32)
    positions = list(range(0, max(1, total - chunk_size + 1), step))
    if positions[-1] + chunk_size < total:
        positions.append(total - chunk_size)

    with torch.no_grad():
        for pos in positions:
            seg = mix[:, pos : pos + chunk_size].unsqueeze(0).to(device)
            if device.startswith("cuda"):
                with torch.amp.autocast("cuda", dtype=torch.float16):
                    est = model(seg)
            else:
                est = model(seg)
            est_cpu = est.squeeze(0).float().cpu()
            w = window.clone()
            if fade > 0:
                if pos == 0:
                    w[:fade] = 1.0
                if pos + chunk_size == total:
                    w[-fade:] = 1.0
            out[:, pos : pos + chunk_size] += est_cpu * w.unsqueeze(0)
            weight[pos : pos + chunk_size] += w

    vocals = np.clip(
        (out / weight.clamp(min=1e-6).unsqueeze(0))[:, :n_samples].T.numpy().astype(np.float32),
        -1.0,
        1.0,
    )
    # Measured, never assumed: how far the derived audio sits from the master clock.  The
    # output is exactly as long as the input and is never stretched to look synchronised.
    delay = measure_separation_delay(audio.mean(axis=1), vocals.mean(axis=1), sr)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out_path.with_suffix(".tmp.wav")
    sf.write(str(tmp_out), vocals, sr, subtype="PCM_16")
    tmp_out.replace(out_path)
    with out_path.open("rb") as stream:
        out_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "is_mock": False,
        "output_vocals_path": str(out_path),
        "output_sha256": out_sha,
        "sample_rate": sr,
        "channels": 2,
        "samples": int(n_samples),
        "device": device,
        "measured_delay_samples": int(delay["delay_samples"]),
        "delay_ms": delay["delay_ms"],
        "delay_confidence": delay["confidence"],
        "delay_reliable": bool(delay["reliable"]),
    }


def _execute_embed(root: Path, kwargs: dict, execution: dict):
    import numpy as np
    import soundfile as sf
    import torch

    # Add backend root so standalone Apache-2.0 campplus_model can be imported without FastAPI
    backend_root = Path(__file__).resolve().parents[2]
    if str(backend_root) not in sys.path:
        sys.path.insert(0, str(backend_root))
    from shine.voiceops.campplus_model import CAMPPlus, extract_campplus_fbank

    device = str(execution.get("device") or "cpu")
    cpu_threads = execution.get("cpu_threads")
    if device == "cpu" and isinstance(cpu_threads, int) and cpu_threads > 0:
        torch.set_num_threads(cpu_threads)

    in_path = Path(kwargs["audio_path"]).resolve()
    if not in_path.is_file():
        raise ValueError("SDK_AUDIO_PATH_MISSING")
    audio, sr = sf.read(str(in_path), dtype="float32", always_2d=True)
    mono = audio.mean(axis=1).astype(np.float32)
    master_mono = None
    master_sr = sr
    if kwargs.get("master_path"):
        mp = Path(kwargs["master_path"]).resolve()
        if mp.is_file():
            m_audio, master_sr = sf.read(str(mp), dtype="float32", always_2d=True)
            master_mono = m_audio.mean(axis=1).astype(np.float32)

    ckpt_path = root / "campplus_cn_common.bin"
    model = CAMPPlus(feat_dim=80, embedding_size=192)
    sd = torch.load(str(ckpt_path), map_location="cpu", weights_only=True)
    model.load_state_dict(sd, strict=True)
    model.eval().to(device)

    import librosa

    observations = []
    source_sr = int(kwargs.get("sample_rate") or sr)
    # Master-sample windows are read from the derived audio through its measured clock offset.
    delay_samples = int(kwargs.get("delay_samples") or 0)
    for win in kwargs["windows"]:
        s_master = int(win["start_sample"])
        e_master = int(win["end_sample"])
        s_idx = max(0, min(len(mono), int(round(s_master * sr / float(source_sr))) + delay_samples))
        e_idx = max(s_idx, min(len(mono), int(round(e_master * sr / float(source_sr))) + delay_samples))
        seg = mono[s_idx:e_idx]
        rms = float(np.sqrt(np.mean(seg * seg))) if len(seg) > 0 else 0.0
        leak = 0.0
        if master_mono is not None and len(seg) > 0:
            ms_idx = max(0, min(len(master_mono), int(round(s_master * master_sr / float(source_sr)))))
            me_idx = max(ms_idx, min(len(master_mono), int(round(e_master * master_sr / float(source_sr)))))
            m_seg = master_mono[ms_idx:me_idx]
            m_rms = float(np.sqrt(np.mean(m_seg * m_seg))) if len(m_seg) > 0 else 0.0
            if m_rms > 1e-6:
                # High ratio of (mix - vocal) energy relative to mix suggests heavy accompaniment
                leak = max(0.0, min(1.0, 1.0 - min(1.0, rms / m_rms)))
        emb_list = None
        if len(seg) >= int(sr * 0.25) and rms >= 1e-4:
            seg16 = librosa.resample(seg, orig_sr=sr, target_sr=16000) if sr != 16000 else seg
            if len(seg16) >= 400:
                feat = extract_campplus_fbank(torch.from_numpy(seg16))
                if feat.shape[0] >= 10:
                    with torch.no_grad():
                        emb = model(feat.unsqueeze(0).to(device)).squeeze(0).float().cpu().numpy()
                    emb_list = [round(float(x), 6) for x in emb.tolist()]
        observations.append(
            {
                "window_id": win["window_id"],
                "line_id": win.get("line_id"),
                "source_kind": win.get("source_kind", "vocal_window"),
                "start_sample": s_master,
                "end_sample": e_master,
                "rms": round(rms, 6),
                "leakage_ratio": round(leak, 4),
                "embedding": emb_list,
                "model_id": "campplus-cn-common",
                "preprocess_version": "fbank80_16k_mean_nor_v1",
            }
        )
    return {"is_mock": False, "observations": observations, "device": device}


def execute(body):
    role, method, root = verify_request(body)
    execution = verify_execution(body.get("execution"))
    if role == "separate":
        return _execute_separate(root, body["kwargs"], execution, budget_mb=body["package"].get("resource_mb"))
    if role == "embed":
        return _execute_embed(root, body["kwargs"], execution)

    import numpy as np
    import torch

    device = str(execution.get("device") or "cuda:0")
    if device.startswith("cuda"):
        budget = body["package"].get("resource_mb")
        if not budget or not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < budget * 1024**2:
            raise ValueError("VOICE_PHYSICAL_GPU_BUDGET_UNAVAILABLE")
    else:
        cpu_threads = execution.get("cpu_threads")
        if isinstance(cpu_threads, int) and cpu_threads > 0:
            torch.set_num_threads(cpu_threads)

    kwargs = dict(body["kwargs"])
    if "audio_path" in kwargs:
        audio_path = kwargs.pop("audio_path")
        kwargs["audio"] = _read_wav_mono_bounded(audio_path)
    for key in {"audio", "ref_audio"} & set(kwargs):
        samples, rate = kwargs[key]
        if not isinstance(rate, int) or not 8000 <= rate <= 192000 or not 0 < len(samples) <= rate * 120:
            raise ValueError("SDK_REFERENCE_AUDIO_CONTRACT_INVALID")
        data = np.asarray(samples, dtype=np.float32)
        if data.ndim != 1 or not np.isfinite(data).all():
            raise ValueError("SDK_REFERENCE_AUDIO_CONTRACT_INVALID")
        kwargs[key] = data, rate
    if role in {"design", "base"}:
        from qwen_tts import Qwen3TTSModel

        cls = Qwen3TTSModel
    elif role == "asr":
        from qwen_asr import Qwen3ASRModel

        cls = Qwen3ASRModel
    else:
        from qwen_asr import Qwen3ForcedAligner

        cls = Qwen3ForcedAligner

    dtype_name = str(execution.get("dtype") or ("bfloat16" if device.startswith("cuda") else "float32"))
    dtype = getattr(torch, dtype_name, torch.float32 if device == "cpu" else torch.bfloat16)
    load_kwargs = {"device_map": device, "local_files_only": True}
    if device.startswith("cuda") or "dtype" in execution:
        load_kwargs["dtype"] = dtype
    model = cls.from_pretrained(str(root), **load_kwargs)
    result = getattr(model, method)(**kwargs)
    output = {"is_mock": bool(getattr(model, "is_mock", False))}
    if role in {"design", "base"}:
        waves, rate = result
        if len(waves) != 1 or not 8000 <= rate <= 192000 or not 0 < len(waves[0]) <= rate * 120:
            raise ValueError("SDK_GENERATED_AUDIO_CONTRACT_INVALID")
        samples = np.asarray(waves[0])
        if samples.ndim != 1 or not np.isfinite(samples).all():
            raise ValueError("SDK_GENERATED_AUDIO_CONTRACT_INVALID")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(rate)
            audio.writeframes(
                b"".join(struct.pack("<h", max(-32768, min(32767, round(float(x) * 32767)))) for x in samples)
            )
        output["audio_pcm16_base64"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    elif role == "asr":
        output["transcript"] = {
            "text": result[0].text,
            "language": result[0].language,
            "speaker": "UNKNOWN",
            "confidence": 0,
        }
    else:
        output["words"] = [
            {"text": word.text, "start_time": word.start_time, "end_time": word.end_time} for word in result[0]
        ]
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=str, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ready", type=Path, required=True)
    args = parser.parse_args()
    pending_ready = args.ready.with_suffix(".tmp")
    pending_ready.write_text(json.dumps({"pid": os.getpid()}), encoding="utf8")
    pending_ready.replace(args.ready)
    for pkg_part in reversed([p for p in str(args.packages).split(os.pathsep) if p.strip()]):
        sys.path.insert(0, str(Path(pkg_part).resolve()))
    try:
        content = sys.stdin.buffer.read(32 * 1024**2 + 1)
        if len(content) > 32 * 1024**2:
            raise ValueError("SDK_REQUEST_TOO_LARGE")
        result = execute(json.loads(content))
    except Exception as exc:
        # The code is the stable contract; the message tail only helps the parent say what went
        # wrong (an out-of-memory tensor, a missing operator) instead of a bare class name.
        traceback.print_exc(file=sys.stderr)
        code = str(exc)
        result = {"error_code": code if re.fullmatch(r"[A-Z0-9_]{1,80}", code) else type(exc).__name__}
        result["error_detail"] = " ".join(code.split())[:400]
        args.output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")
        return 1
    args.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
