# 中英雙語 STT 候選實測 — 2026-09-18

本次在 Apple M5 Pro、48 GB、macOS 26.6.2 上比較實際可部署的模型與執行版本。這是小型本機選型測試，並非重現完整排行榜，也不是 Discord 端到端延遲測試。選型測試期間正式 bot 設定與依賴未切換。隨後已按使用者選擇接入 Qwen 0.6B，見[部署記錄](QWEN_ASR_SWITCH_2026-09-18.zh.md)。

## 口碑與排行榜如何影響選型

- **Qwen3-ASR 與 Whisper** 都有使用者推薦，也都有相反案例；例如 Qwen 的噪音處理受到好評，但另有使用者回報漏掉語句。這些討論適合找候選和失敗模式，不能視為統計排名。[使用者比較](https://www.reddit.com/r/LocalLLaMA/comments/1u9ggke/whats_the_best_open_speech_to_text_today/)、[反例討論](https://www.reddit.com/r/LocalLLaMA/comments/1rq118c/qwen3_asr_seems_to_outperform_whisper_in_almost/)。
- Hugging Face 榜單的 2026-09-18 英文公開八資料集 CSV 中，平均 WER 為：Qwen 1.7B **4.31%**、Qwen 0.6B **5.05%**、Fun-ASR-Nano **5.74%**、Whisper Turbo **6.36%**、Nemotron 3.5 **7.88%**。這不是加上私有資料後的完整 UI 排名，也不是中文排名；不同部署和 GPU 吞吐量不能直接套到 Mac。[固定版本原始 CSV](https://huggingface.co/datasets/hf-audio/open-asr-leaderboard-results/blob/19aa77a9ec5cb8aa353670a97a603794979e75d7/english_short_latest.csv)、[榜單方法](https://github.com/huggingface/open_asr_leaderboard)。
- **FireRedASR2** 的中文與混說能力及作者公布的中文比較值得驗證，因此納入測試；作者的 NVIDIA GPU 加速結果不代表 Mac 效能。[官方報告與實作](https://github.com/FireRedTeam/FireRedASR2S)。
- **Moonshine** 納入輕量方案；其中文 Tiny Streaming 與英文 Small Streaming 分開測，不能因為有兩個語言模型就稱為同一個雙語模型。[可用模型](https://moonshine-voice.readthedocs.io/en/latest/models/available-models/)。
- **Nemotron 3.5** 是原生串流且包含普通話的候選；**Parakeet TDT v3** 則因不含中文而排除主要選型。[Nemotron 模型卡](https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b)、[Parakeet 語言清單](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)。

## 同一批測試音訊

固定亂數種子 `20260918`，從 test split 篩出 2–18 秒的片段：

| 類型 | 數量 | 來源與限制 |
| --- | ---: | --- |
| 真人普通話 | 30 | FLEURS，朗讀語音 |
| 真人英文 | 30 | FLEURS，朗讀語音 |
| 自然中英混說 | 30 | ASCEND 真實對話；此子集只有兩位說話者 |
| 合成短句與喚醒詞 | 8 | 專案既有 fixtures；包含低音量、噪音及 hello 混說 |
| 非語音 | 2 | 3 秒靜音、固定種子的白噪音 |

來源：[FLEURS，CC BY 4.0](https://huggingface.co/datasets/google/fleurs)、[ASCEND，CC BY-SA 4.0](https://huggingface.co/datasets/CAiRE/ASCEND)。選出的音訊與逐句來源只保存在被 Git 忽略的 `data/benchmarks/stt-review/`。訓練資料是否包含這些公開測試集未核實。

中文以簡繁統一、去除標點空白後的 CER 計分；英文使用 Transformers Whisper 英文正規化後的 WER；混說以每個漢字和每個英文單詞為單位計算 MER。錯誤率越低越好，插入大量錯字時可超過 100%。沒有把錯誤率直接稱為「準確率」。數字寫法、縮寫及口語贅詞仍可能影響分數。

混說有一段參考文字含 `[UNK]`，其真實目標無法確定；所有模型的主要 MER 都一致排除這一段，使用 **29 段**，而原始 JSONL 保留完整 30 段的結果。其餘片段未依模型表現篩除。

## 整段辨識結果

11 種配置各跑 100 段，合計 **1,100 次正式推論，0 次推論例外**；暖機不計入。下表錯誤率分別使用 30 段中文、30 段英文、29 段混說。運算時間使用全部 90 段真人語音的中位數，越低越好。

| 本機配置 | 中文 CER | 英文 WER | 混說 MER | 整段運算中位數 | 行程最高 RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Qwen3-ASR 0.6B，8-bit** | **7.93%** | **8.36%** | **11.40%** | **184 ms** | 1,554 MiB |
| Qwen3-ASR 1.7B，8-bit | 6.73% | 7.76% | 11.16% | 370 ms | 2,953 MiB |
| **Fun-ASR-Nano，BF16** | **6.73%** | **9.10%** | **11.16%** | **226 ms** | 2,249 MiB |
| FireRedASR2-AED，FP32 | 13.36% | 11.34% | 10.45% | 876 ms | 5,059 MiB |
| Whisper large-v3-turbo，FP16 | 8.57% | 9.55% | 16.63% | 387 ms | 1,869 MiB |
| SenseVoiceSmall，CPU | 9.22% | 13.13% | 13.78% | 582 ms | 3,216 MiB |
| Nemotron 3.5，8-bit | 22.03% | 13.58% | 25.18% | 580 ms | 1,277 MiB |
| Moonshine 中文 Tiny Streaming | 15.21% | 83.58% | 29.45% | 110 ms | 868 MiB |
| 現有 Zipformer 2023 雙語 | 15.12% | 82.54% | 20.43% | 191 ms | 697 MiB |
| Zipformer 2025 中文 | 14.84% | 100.00% | 26.37% | 299 ms | 953 MiB |
| Moonshine 英文 Small Streaming，單語對照 | 230.69% | 13.13% | 123.52% | 422 ms | 1,654 MiB |

現有 Zipformer 的英文結果指 **Hinata 中文 persona 選中的 2023 雙語 checkpoint**，不是英文 persona 使用的另一個純英文 checkpoint。Moonshine 英文模型不是雙語候選；讓它辨識中文僅用來確認語言不匹配的後果。

Qwen 0.6B 對目前雙語基準的改善在這個子集很明顯；但 Qwen 1.7B 與 Fun-ASR-Nano 相對 0.6B 的小差距不足以宣布普遍勝出。FireRed 的混說分數最好，卻只比 Qwen/Fun-ASR 少數幾個 token 錯誤，不能為此忽略較長的運算時間。

## 具體失敗案例

- Qwen 0.6B、1.7B 和 Fun-ASR-Nano 都通過 8 個合成短句的正規化文字比對，包括完整「一點點點」和 `hello`。
- FireRed 把合成例句的 `hello` 寫成「哈喽」；意義接近，但沒有保留英文拼法。
- Moonshine 中文版在「你好」輸出「你好你好」，單獨喚醒詞少了一個字。
- 純靜音測試：Fun-ASR-Nano 輸出「我也不知道。」；Whisper Turbo 輸出 `Thank you.`，白噪音另輸出 `you`。這些是未經外部 VAD 篩選的模型輸出，不能等同正式 bot 一定會發話。
- Qwen 1.7B 曾把一段中英混說整句改成英文；支援兩種語言不代表每次都能保留原本的語言切換。
- SenseVoice 也在兩個非語音樣本產生文字；其餘模型在這兩段未產生文字，也不代表已證明不會幻覺；樣本數只有 2。

## 部署版本與計時

- Qwen 0.6B／1.7B：MLX 8-bit；Nemotron：MLX 8-bit、auto 語言、`[56,3]` context。
- Fun-ASR-Nano：新版 `fun_asr_nano` 架構的 BF16 MLX checkpoint；舊 `funasr` 架構的 8-bit 轉換雖已下載，但未混用於本輪結果。
- FireRedASR2-AED：MLX FP32，beam 3；Whisper large-v3-turbo：mlx-whisper FP16、自動語言。
- Moonshine：官方量化 ORT 中文 Tiny／英文 Small；整段測試關閉內建 VAD。
- Zipformer：sherpa-onnx 1.13.2、CPU 2 threads；舊 2023 雙語與 2025 中文模型分開測。
- SenseVoice：專案既有本機權重，CPU，獨立測試環境中的 FunASR 1.3.14。

每個模型使用獨立行程，依序跑，沒有同時執行模型推論。音訊預先讀入，載入與一次暖機另記；正式每段跑一次。計時包含該執行版本的特徵處理與解碼，不包含檔案讀取、評分、下載、Discord、VAD 停頓等待或 LLM/TTS。逐次耗時分布來自不同音訊，不是同一句重複 100 次。

**整段運算時間不能當成說完後等待時間。** Zipformer 在說話過程中已完成大部分計算；其他模型即使整段處理很快，批次接入仍可能增加句尾等待。本次另外使用按時間送入的串流測試檢查這個差異。

實測是「模型＋轉換＋執行版本」的比較，沒有逐一驗證 MLX 轉換與原始 PyTorch 的輸出等價。尤其 FireRed/Nemotron 若落後，不能直接推論其原始模型在所有平台都較差。小差距也可能受本機背景工作和順序影響。

## 按時間送入的串流結果

另外跑了 **8 種設定 × 10 段 = 80 次正式串流測試**。每 100 ms 才送入當下可取得的音訊；每種設定包含兩段中文、兩段英文、兩段混說、三段合成短句與一段靜音。真人片段按長度選每組最短兩段，因此這是低延遲功能檢查，不能拿它的錯誤率代表完整資料集。

下表「檔案結束後」包括最後一塊運算和收尾，但**不包括正式 bot 的 500 ms endpoint 等待**，也不是最後有聲取樣點起算。首個 partial 是任何非空輸出，可能還不正確，不能直接當成可交給 LLM 的穩定文字。

| 設定 | 首個非空 partial 中位數 | 檔案結束後 p50 / p90 | 判斷 |
| --- | ---: | ---: | --- |
| Zipformer 2023 雙語 | 821 ms | 24.9 / 32.7 ms | 收尾快，但兩段英文最後都空白 |
| Nemotron，320 ms context geometry | 1,330 ms | 32.9 / 34.9 ms | 可以持續串流，但完整測試準確度不足以優先替換 |
| Moonshine 中文，500 ms 更新 | 1,020 ms | 24.8 / 39.9 ms | 中文串流可用；英文不合需求 |
| Moonshine 英文，500 ms 更新 | 545 ms | 110.1 / 296.2 ms | 單語對照；中文不合需求，串流靜音亦出現非空 partial |
| Qwen 0.6B，0.5 秒，latency | 599 ms | 61.3 / 74.5 ms | 不通過：漏整句、重複、錯字 |
| Qwen 0.6B，0.5 秒，accuracy | 602 ms | 144.4 / 158.7 ms | 不通過：句尾修正沒有解決前面錯誤 |
| Qwen 0.6B，2 秒，latency | 2,138 ms | 104.2 / 116.4 ms | 中文改善，但英文仍漏掉內容和重複 |
| Qwen 0.6B，2 秒，accuracy | 2,134 ms | 168.1 / 221.9 ms | 英文問題仍在；合成 hello 例句出現整句重複 |

Qwen 串流使用獨立的 `mlx-qwen3-asr` 套件、相同 0.6B 8-bit 權重。額外將這 10 段用該套件的**整段模式**辨識，與主要 `mlx-audio` 整段結果 **10/10 原字串完全相同**。因此這次失敗不能簡單歸因於載錯權重；證據指向測到的串流切分／解碼路徑。這不代表官方 vLLM 串流或其他實作一定有同樣問題。

另外，在原專案 `.venv` 用相同權重重跑 10 段英文，Zipformer 與隔離環境 **10/10 輸出完全相同**，排除了這十段結果由測試環境變動引起的解釋。

## 建議

1. **雙語＋速度折衷：優先考慮 Qwen3-ASR 0.6B MLX 8-bit。** 這批中文和混說錯誤明顯少於現有雙語模型；整段運算約 184 ms，中英混說時也較能保留英文。不要直接使用本次未通過的社群串流設定。
2. **中文優先：Fun-ASR-Nano 是第二個值得接入比較的方案。** 中文分數與 Qwen 1.7B 相同，整段中位數 226 ms；但需處理已觀察到的靜音誤輸出，並保留外部語音活動判斷。
3. **Qwen 1.7B 暫不優先。** 這個小子集只換來少量文字改善，運算中位數約為 0.6B 的兩倍；若後續真實聊天錄音顯示名字、口音或長句有較大改善再重新考慮。
4. **本輪不選 FireRed、Nemotron、Moonshine 或 Whisper Turbo 作為雙語速度升級。** FireRed 的混說分數漂亮，但本機較慢；另外幾個在這次語言、辨識品質或非語音輸出方面沒有形成更好的整體折衷。

目前程式已開啟 `speculative_asr`：停頓 300 ms 預跑，500 ms 判定結束，且只有音訊未新增才採用預跑結果。Qwen 0.6B 的整段耗時有機會被這約 200 ms 的等待窗口吸收，但這只是**可驗證的接入方案**，本輪尚未實作或測得端到端收益。它還可能影響現有 streaming partial 驅動的 speculative LLM，必須同時測文字穩定性、搶話恢復和首次可播放音訊，而不能單憑 184 ms 宣稱 bot 更快。

正式 STT 仍是原設定；情緒模型仍獨立運行。本輪只建立比較工具與報告，沒有重啟 bot、加入 Discord 語音或發送訊息。

## 重現與原始記錄

隔離環境：`/tmp/echotwin-stt-review`。版本鎖定輸出在 `data/benchmarks/stt-review/requirements.txt`；模型 snapshot、語料 revision、抽樣 row 和逐句原文皆有保存。

```sh
/tmp/echotwin-stt-review/bin/python scripts/bench_stt_candidates.py --prepare
/tmp/echotwin-stt-review/bin/python scripts/bench_stt_candidates.py --model qwen-0.6b
/tmp/echotwin-stt-review/bin/python scripts/bench_stt_streaming_candidates.py --model nemotron
/tmp/echotwin-stt-review/bin/python scripts/summarize_stt_candidates.py
```

`--prepare` 讀取已下载資料的路徑 manifest；重新在其他電腦執行前需依保存的 repository/revision 取得模型與資料。`models.json`、`datasets.json`、`ascend-path.txt`、`funasr-path.txt`、`moonshine.json` 記錄本次資產路徑。每模型 `.jsonl` 保存逐句輸出，`summary.json` 保存彙總及以片段為單位的 paired bootstrap。Bootstrap 不代表跨說話者的泛化保證。

驗證：三個 benchmark Python 檔案通過編譯檢查；隔離環境 `pip check` 通過；`git diff --check` 通過。正式應用程式碼未修改，因此沒有為此重跑整套應用測試。
