# First-boot touchscreen preview

The K2 Unlocked simulator can show installation verification, a confirmed
boot, the hardware review, and a failed verification before Klipper connects.

```sh
sh developer-tools/preview.sh --case first-boot-install
sh developer-tools/preview.sh --case first-boot-update
sh developer-tools/preview.sh --case first-boot-ready
sh developer-tools/preview.sh --case first-boot-stock
sh developer-tools/preview.sh --case first-boot-checklist
sh developer-tools/preview.sh --case first-boot-failed
```

The platform writes `/run/k2-unlocked/update/installation.json` atomically.
The touchscreen recognizes a stable `attempt_id`, `kind` of `install` or
`update`, and `state` of `pending`, `confirmed`, or `failed`. It can also
show `message`, `report_path`, and `fallback`; fallback instructions require
`fallback_verified: true`. The backend checks the file during the startup
window and while a verification is pending. It stops after a terminal result.

The preview checklist explains the intended checks. Live calibration,
persistent setup completion, and the platform's early-boot display fallback
are separate from this first pass.
