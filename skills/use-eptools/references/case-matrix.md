# eptools case matrix

| Situation | Public input | Expected pause/action | Important limitation |
|---|---|---|---|
| Normal WXT | One `pointed` observation | Optional region review | Exactly one observation |
| WXT auto-followup | Same-obsid `pre_pointed`; after CMOS14 and CMOS37 as `post_pointed`; `auto_obs=True` | Optional region review | Slew files auto-discovered; legacy layout only |
| FXT ordinary/faint | `FXTSource`; `review_pileup="if_bright"` | Usually none | Requires EP credentials and derived Docker image |
| FXT login captcha | Existing FXT job | `awaiting_captcha`; download then `provide_captcha` | May repeat after an incorrect code |
| FXT bright/pile-up | Existing FXT job | `needs_review`; edit active CSV then `resume` | Keep stable observation identity and inspect diagnostics |
| Reconnect | UUID plus pipeline name | None | Use the same host/credentials/client configuration |
| Full raw download | `options={"include_raw": True}` | None | Large transfer; default excludes Level-1 archives |

## WXT role mapping

Use `pre_pointed` and `post_pointed` for new calls. Accept `pre_slew` and `post_slew` only as backward-compatible aliases. The server adapter emits the positional legacy order:

```text
all pre-pointed entries -> after CMOS14 -> after CMOS37
```

The legacy pipeline then adds Level-1 slew events automatically. Never add a fake `role="slew"` entry.

## Job state actions

```text
queued/staging/downloading/running -> wait
awaiting_captcha                  -> download, provide_captcha, wait
needs_review                     -> download, inspect/edit, resume, wait
completed                        -> download and validate
failed                           -> download logs and diagnose
```

