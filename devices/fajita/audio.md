# fajita Audio: SDM845 ADSP + NXP TFA9894 Smart PA

## Hardware Summary (verified from `.work/fajita.dts` & `.work/fajita-touch-overlay06.dts`)

| Component | Details | Source |
| --- | --- | --- |
| **Audio DSP (ADSP)** | `pil_adsp_mem` @ `0x8c500000`, size `0x1a00000` (26 MiB); firmware `image/adsp.mdt` in `modem_a` | `fajita.dts:19354` |
| **Bottom Speaker Smart PA** | **NXP TFA9894** (`nxp,tfa9894`), I2C addr **`0x34`** on **`qupv3_se4_i2c`** | `fajita-touch-overlay06.dts:5301,7454` |
| **Smart PA Reset GPIO** | TLMM **GPIO 69** (`0x45`, active high) | `fajita-touch-overlay06.dts:5304` |
| **Audio Codec** | Qualcomm **WCD9341 (`tavil_codec`)** on SLIMbus `slim@171c0000` | `fajita.dts:3163`, `overlay06:3715` |
| **USB-C Audio Switch** | Fairchild **FSA4480** (`fsa,fsa4480`), I2C addr `0x42` | `fajita-touch-overlay06.dts:5316` |
| **Existing HakiOS Sink** | `/dev/redwood-audio` (`bsd/dev/redwood_audio.c`) receives PCM from iOS `mediaserverd` | `redwood_audio.c` |

## Bring-Up Roadmap

Unlike GPU/touch/buttons/Wi-Fi, `ref/dipper-xnu` does **not** have a working SDM845 speaker driver yet (`redwood_speaker.c` is for SC7280 + Awinic AW88261). Bringing up audio on OnePlus 6T requires 4 incremental steps:

1. **Phase 1 — ADSP Bring-Up (`mi8_rproc.c` steps 5..8)**
   - Boot `image/adsp.mdt` from `modem_a` into `0x8c500000` (`0x1a00000`) via TrustZone PAS image 1 and verify ADSP GLINK/APR channel comes up.
   - Note: `mi8_rproc.c` already has the SDM845 ADSP PAS loader (`step_header`, `step_image`, `step_start`); we already updated its ADSP size check to `0x01a00000`.
2. **Phase 2 — TFA9894 I2C Probe & Init (`fajita_tfa9894.c`)**
   - Reuse the bit-banged TLMM I2C pattern from `fajita_synaptics.c` / `redwood_speaker.c` on `qupv3_se4_i2c` to probe `0x34` (read TFA9894 `VERSION` register `0x03`, expected `0x0094` / `0x1094` / `0x2094`).
   - Load NXP TFA9894 container/profile registers from OnePlus 6T's `/vendor/firmware/tfa98xx.cnt` (with `redwood_guard.c` amplitude protection).
3. **Phase 3 — Q6AFE / Q6ASM PCM Stream over APR**
   - Open ADSP `APR` service (`afe` + `asm`), configure the Primary/Quaternary MI2S/TDM port driving TFA9894, and start the bit clock (`BCLK` / `WS`) before unmuting TFA9894.
4. **Phase 4 — Hook `/dev/redwood-audio` Sink**
   - Connect `redwood_audio.c`'s PCM write callback to Q6ASM `ASM_DATA_CMD_WRITE_V2` so iOS `mediaserverd` plays directly through the bottom speaker.
