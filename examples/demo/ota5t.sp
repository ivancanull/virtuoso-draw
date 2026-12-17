* Five-transistor OTA with a bias mirror, open-loop test bench
VDD vdd 0 1.2
VINP vinp 0 0.6
VINN vinn 0 0.6
IBIAS vdd ibias 15u
M6 ibias ibias 0 0 nch
M5 tail ibias 0 0 nch
M1 n1 vinp tail 0 nch
M2 vout vinn tail 0 nch
M3 n1 n1 vdd vdd pch
M4 vout n1 vdd vdd pch
CL vout 0 1p
.end
