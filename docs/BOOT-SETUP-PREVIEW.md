# First-boot touchscreen preview

The K2 Unlocked simulator can show installation verification, a hardware review with editable switches, and sample progress after confirmation.

```sh
sh developer-tools/preview.sh --case first-boot-install
sh developer-tools/preview.sh --case first-boot-update
sh developer-tools/preview.sh --case first-boot-ready
sh developer-tools/preview.sh --case first-boot-stock
sh developer-tools/preview.sh --case first-boot-checklist
```

The platform writes `/run/k2-unlocked/update/installation.json` atomically.
The touchscreen recognizes a stable `attempt_id`, `kind` of `install` or
`update`, and `state` of `pending`, `confirmed`, or `failed`. A failed result stops the
verification view and leaves the usual printer status visible. The backend checks the file during the startup
window and while a verification is pending. It stops after a terminal result.

The preview shows sample progress. Saving the hardware choices, live calibration,
persistent setup completion, and the platform's early-boot display fallback
are separate from this first pass.
