# First-boot touchscreen preview

The touchscreen opens Home at startup. Home shows installation or update verification while it is pending. The simulator also shows the optional hardware review and sample calibration progress. Open the hardware review from the Hardware settings page after verification succeeds.

```sh
sh developer-tools/preview.sh --case first-boot-install
sh developer-tools/preview.sh --case first-boot-update
sh developer-tools/preview.sh --case first-boot-ready
sh developer-tools/preview.sh --case first-boot-stock
sh developer-tools/preview.sh --case first-boot-checklist
```

The platform writes `/run/k2-unlocked/update/installation.json` atomically.
The touchscreen recognizes a stable `attempt_id`, a `kind` of `install` or
`update`, and a `state` of `pending`, `confirmed`, or `failed`. If verification fails,
Home shows the failure and offers **Review details**. The backend checks the file
during startup and while verification is pending. It stops after a terminal result.

The preview shows sample progress. Saving the hardware choices, live calibration,
persistent setup completion, and the platform's early-boot display fallback
are separate from this first pass.
