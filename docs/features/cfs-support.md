# CFS support

Manage up to four CFS units. See each slot and load or unload filament. Change filament settings, including material and colour, to match the spool in each slot. Offline units are removed from new selections until they return.

[RFID filament identification](rfid-filament-identification.md) recognises tagged spools and displays their reported details. Supported CFS drivers also provide options to refresh a slot or read tags at insertion and startup.

![One CFS](images/filament.png)

![Several CFS units](images/multi-cfs.png)

## Add details for a new spool

If the CFS can’t identify a new spool, tap **Add details** to open its slot. Choose the material and colour, then tap **Save**. If you insert several spools together, the screen prompts for the first slot only. Open **Filament** to edit the others.

![New filament in slot 1D with the Add details button](images/filament-insertion.png)

## Choose a filament colour

Open **Edit** for a slot and tap the colour swatch. Pick a preset or tap the button beside **Hex colour** to enter six hexadecimal digits. Save the slot to apply the change.

[Automatic refill](automatic-filament-refill.md) matches the material and exact colour code. For example, use `FFFFFF` to match a spool identified as pure white.

![Filament colour picker with pure white selected](images/filament-colour-picker.png)
