# Fluidd and Mainsail

Choose your default web interface in **Settings → Software → WebUI**. The selected interface opens when you enter the printer's IP address in your browser.

![WebUI switch selecting Fluidd or Mainsail](images/software.png)

Both interfaces remain available on their own ports, regardless of your selection:

| Address | Interface |
| --- | --- |
| `http://PRINTER_IP/` | Your selected default, on port 80 |
| `http://PRINTER_IP:4408/` | Fluidd |
| `http://PRINTER_IP:4409/` | Mainsail |

Replace `PRINTER_IP` with your printer's IP address. Changing the default does not disable the other interface; both connect to the same printer.
