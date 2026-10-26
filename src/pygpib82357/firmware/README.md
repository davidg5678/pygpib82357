# Adapter firmware

The 82357A/B keep no firmware of their own: the host must upload it into the
adapter's Cypress EZ-USB RAM every time the adapter is plugged in.
`pygpib82357` does this automatically.

| File | Adapter | Before upload | After upload |
|---|---|---|---|
| `82357a_fw.hex` | 82357A (EZ-USB AN21xx) | `0957:0007` | `0957:0107` |
| `measat_releaseX1.8.hex` | 82357B (EZ-USB FX2) | `0957:0518` | `0957:0718` |

These files are Agilent's firmware, redistributed unchanged from the
linux-gpib firmware collection, <https://github.com/fmhess/linux_gpib_firmware>
(`agilent_82357a/`). They are not covered by this project's GPL-2.0 license;
they carry whatever terms Agilent/Keysight attached to them.

SHA-256:

```
d13cb211635a5b4f8d59f1d71971adc8351d49bb7e679a1c2d7563de000307e3  82357a_fw.hex
2c40213a3d0d8b7d7cc083b155a5ed094e29767214a9b8aa745486f35ef58664  measat_releaseX1.8.hex
```
