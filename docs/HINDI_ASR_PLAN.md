# Hindi ASR routing plan

The routing is declared in `pipeline/asr_routing.py`. Runtime behavior remains
Whisper large-v3 by default; IndicConformer is not fetched or loaded without
explicit access and opt-in.

| Priority | Route | Model | Role |
|---|---|---|---|
| 1 | IndicConformer 600M multilingual | `ai4bharat/indic-conformer-600m-multilingual` by default | Hindi primary, gated |
| 2 | Oriserve Hindi2Hinglish | Local `MSpider3/whisper-hindi2hinglish-swift-ct2`; approved Apex route in Colab | Hindi-English code-switching, Roman Hinglish |
| 3 | Whisper large-v3 | `openai/whisper-large-v3` | English/general fallback |

IndicConformer is documented as a potentially stronger Hindi route (reported
Vaani Hindi WER: approximately 13.2 versus approximately 26.8 for Whisper
large-v3). These reported figures are model-plan context, not a local benchmark.
Hinglish/code-switch routing puts Oriserve first; Whisper remains the runnable
Colab baseline until IndicConformer access and an inference adapter are ready.

To enable the gated route in Colab:

1. Request access to the chosen IndicConformer model on Hugging Face and accept
   its terms.
2. Store the Hugging Face token in Colab Secrets; do not put it in notebook
   source or logs, and expose it to the runtime only through the `HF_TOKEN`
   environment variable.
3. Set `VJ_ENABLE_INDIC_CONFORMER=1` and optionally
   `VJ_INDIC_CONFORMER_MODEL=<granted-model-id>` in the Colab runtime.

If access, credentials, or the optional route are unavailable, routing falls
back to Oriserve for Hinglish candidates and Whisper large-v3 for general ASR.
The existing glossary prompt is spelling guidance only: names such as
Shreyansh and Shivangi are not evidence and must not be used to fill uncertain
transcript content.
