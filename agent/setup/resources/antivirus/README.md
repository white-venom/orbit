# Pictures for "Allow PC Helper in your antivirus" (Orbit Setup)

Orbit Setup shows one of these pictures next to the steps for each antivirus (`agent/setup/src/Setup/AntivirusPage.cs`).
`infra/tools/New-OrbitSetupExe.ps1` builds every `*.png` in this folder into Orbit-Setup.exe as `Orbit.Antivirus.<file name>`.
**There are none yet:** until a real screenshot is here, Setup shows the steps for that antivirus alone (no picture),
so nothing unfinished reaches a user. Add each real screenshot below with exactly its file name, then rebuild Orbit
Setup. Only real screenshots go in this folder (no placeholders). The Setup self-test checks that every picture built
in belongs to a known antivirus and loads.

## How to take them

- A lab PC (not a staff PC), English Windows and English antivirus screens, light theme.
- The window only, not the whole screen (Win + Shift + S, window mode), then crop to the part with the buttons named in
  the steps.
- The folder field must show `C:\Program Files\Orbit` (the first folder Orbit asks to allow).
- No names, PC names, IP addresses or licence keys in the picture.
- PNG, about 640 x 400 pixels (Setup shows it at 300 x 186, scaled to fit). Keep each file under 150 KB.

## The pictures

| File | Antivirus | Screenshot to capture |
|---|---|---|
| `defender.png` | Windows Security (Microsoft Defender), Windows 10 / 11 | Windows Security > Virus & threat protection > Manage settings > Exclusions > Add or remove exclusions, after **Add an exclusion > Folder** with `C:\Program Files\Orbit`: the Exclusions list showing the Orbit folder. |
| `quickheal.png` | Quick Heal Total Security / Internet Security (also the picture for Seqrite) | Quick Heal > Files & Folders > Exclude Files & Folders > **Add**: the dialog with `C:\Program Files\Orbit` and the scan types ticked. |
| `k7.png` | K7 Total Security / Antivirus Premium | K7 > Settings > Antivirus and Antispyware > Scan Exclusions (Exclusion List) > **Add > Folder**: the dialog with `C:\Program Files\Orbit` and "include subfolders". |
| `escan.png` | eScan Internet Security Suite / Total Security | eScan Protection Center > File Anti-Virus > Settings > Exclude by folders/files > **Add**: the dialog with `C:\Program Files\Orbit` and subfolders included. |
| `kaspersky.png` | Kaspersky Standard / Plus / Premium (Endpoint Security looks different: IT uses the policy) | Kaspersky > Settings > Security settings > Threats and Exclusions > Manage exclusions > **Add**: the dialog with `C:\Program Files\Orbit` and all components ticked. |
| `bitdefender.png` | Bitdefender Total Security / Antivirus Plus | Bitdefender > Protection > Antivirus > Open > Settings > Manage exceptions > **Add an exception**: the dialog with `C:\Program Files\Orbit` and the protections switched on. |
| `symantec.png` | Norton 360 / Norton AntiVirus (also the picture for Symantec Endpoint Protection) | Norton > Settings > Antivirus > Scans and Risks > Items to Exclude from Scans > Configure > **Add folders**: the dialog with `C:\Program Files\Orbit` and "include subfolders". |

"Another antivirus" has no picture: Setup shows its general steps only.

If the antivirus' screens differ from the steps in `AntivirusPage.cs` (menus move between versions), update the steps
there and the same steps in `docs/setup/antivirus-allow-pc-helper.md`.
