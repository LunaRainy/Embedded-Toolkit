# Development roadmap

Status: functional 0.1.0 implementation delivered locally; full v1.0 acceptance remains open.

1. Foundation implemented and tested: package, shell, navigation, themes/language,
   versioned settings, CI configuration. Remote workflow runs still require a push.
2. Calculations implemented and tested: all register acceptance and CRC vectors,
   conversion boundaries; 100% line/branch coverage for the three calculation engines.
3. Firmware implemented and tested: generated ELF32/64 and HEX conversion, binary
   editing/comparison, Flash validation/merge/readback. Explicit finite safety budgets apply.
4. Communication implemented and tested: threaded local serial service and streaming
   protocols. Actual 60-second paced loopback passed; full 60-minute acceptance pending.
5. Logs/performance implemented and tested: bounded scanning, custom formats, regex
   limits, pagination, measured 1 GiB BIN/log inputs. Documented extreme-line limits apply.
6. Release preparation in progress: 310 Windows tests and coverage gates passed,
   documentation and portable Windows build/launch verified. Linux validation underway;
   platform/physical-device qualification and final redistribution review remain open.

Detailed evidence is in docs/VALIDATION.md and docs/REQUIREMENTS.md. No release or remote push.
