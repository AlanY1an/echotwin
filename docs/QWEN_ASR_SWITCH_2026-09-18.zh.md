# Qwen3-ASR 0.6B 切換記錄 — 2026-09-18

本機 `config.yaml` 與 `config.example.yaml` 已切換為 `asr.provider: qwen3_mlx`。
主程式 `.venv` 已安裝依賴，固定版本模型已快取。當時沒有執行中的 bot；下次
啟動會使用新模型。本次沒有登入 Discord、傳送訊息或測試線上通話。

## 辨識與情緒的分工

- **文字**：Qwen3-ASR 0.6B，MLX 8-bit，中文、英文與混說自動辨識。
  persona 語言決定回覆方式，不強制限制辨識語言。
- **情緒**：原有 emotion2vec+ Base 背景分析；失敗時回退 SenseVoice。
  LLM 使用最近完成的情緒結果，可能落後於當句，沒有等待或補送第二則文字。
- **減少等待**：停頓 300ms 預先辨識，500ms 確認句尾；只有音訊未增加時才
  重用預辨識結果。繼續說話會讓舊結果失效，重新辨識完整音訊。
- **併發**：每位使用者獨立音訊緩衝；模型共用，載入、暖機與推論在同一個
  native worker 串行執行。取消 asyncio 等待後，未結束的 Metal 推論仍受序列化
  保護。正常完成和預辨識命中都保留當句 PCM 給情緒分析。

本次使用 `mlx-audio` 的整段辨識，沒有採用先前測試失敗的社群串流模式。
因此本機與示例的 `speculative_llm` 已關閉；Qwen 不提供可觸發它的 streaming
partial。舊版 sherpa 的句尾約 20ms 與提前啟動 LLM 的速度數字不能沿用。
整段運算可與句尾等待重疊，但尚未證明 Discord 端到端回覆更快。

## 版本與安装

驗證環境：Apple M5 Pro、48 GB、macOS 26.6.2、Python 3.11。

| 項目 | 版本 |
| --- | --- |
| 權重 | `mlx-community/Qwen3-ASR-0.6B-8bit` |
| 固定 revision | `89e96d92ba34aca20b3e29fb10cc284097d1219f` |
| mlx-audio | `0.5.4` |
| mlx / mlx-metal | `0.32.2` |
| transformers / tokenizers | `5.17.0` / `0.23.2` |

新安裝使用 `pip install -e ".[dev,qwen-mlx]"`，再執行
`bash scripts/download_models.sh`。Qwen 權重約 1 GB；下載器優先讀取固定版本的
本機快取，缺少時才下載。啟動時載入與暖機一次，多人共用權重。

此依賴組合需要 Apple Silicon / macOS 26；其他平台請在 YAML 選擇
`sherpa_stream`。為保留舊設定的跨平台相容性，省略 `asr.provider` 時的程式
預設值仍為 sherpa。本機及示例 YAML 都已明確指定 Qwen。

## 驗證結果

- `pytest tests/unit tests/integration tests/harness/test_streaming_asr.py -q`：
  **294 passed，1 個付費 API 測試 deselected**。包含新增的 12 項 Qwen 測試，
  涵蓋多人隔離、取消後的 native 推論序列化、下一句緩衝隔離、預辨識命中／失效、
  正式 bot finalization 與情緒音訊傳遞。
- `pytest tests/harness/test_qwen_asr.py -q`：**9 passed**。真實固定權重的 8 個
  既有語音 fixtures 全部通過正規化文字比對；另有 3 秒靜音不產生文字。
- 正式 provider 再跑先前同一批 **100 段音訊**，以 20ms、48k mono int16 分幀
  餵入。98 段語音均有輸出，靜音及白噪音皆空白，100 次完成且音訊保留檢查
  通過。這不表示 98 段逐字全對。
- 90 段真人語音的整段處理中位數 **174ms**，包含正式 provider 重採樣、背景
  worker 排程與推論；暖機不計。這不是 Discord 端到端延遲，也未測多使用者
  同時說話時的排隊時間。
- 正式管線評分：中文 CER **9.77%**、英文 WER **8.36%**、混說 MER **10.21%**
  （同樣排除一段 `[UNK]`），合成短句 8/8 完全符合正規化目標。相較先前直接
  餵入 16k 的選型測試，本次先將資料升採樣為 48k，再經正式重採樣；部分輸出
  改變，中文差異主要含 `802.11` 寫成「八零二點一一」的數字格式，另有同音
  錯字。沒有沿用舊分數冒充正式管線結果。
- 更新 Transformers 後，實際載入並辨識 emotion2vec 主模型與 SenseVoice
  回退模型均成功。模型載入時有原有的 emotion2vec decoder 權重警告。
- `git diff --check`、模型下載腳本 shell 語法檢查通過。`pip check` 仍回報
  環境原有的 `voice-agent 0.1.0` 缺少 `deepgram-sdk`；沒有新增 Qwen 依賴衝突。

逐句結果與計時保存在被 Git 忽略的
`data/benchmarks/stt-review/qwen-provider-verify.json`。模型選型方法與其他模型
對照見[完整比較](STT_BENCHMARK_2026-09-18.zh.md)。

## 回退

將 `asr.provider` 改回 `sherpa_stream` 並重新啟動 bot。若要恢復 streaming
partial 提前請求 LLM，也將 `bot.speculative_llm` 改為 `true`。情緒設定可保持
`emotion2vec`。Qwen 依賴及快取不必刪除。
