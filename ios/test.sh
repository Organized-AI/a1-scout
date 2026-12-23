#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p .build
xcrun swiftc -swift-version 6 -warnings-as-errors A1Scout/{Scout,Service,Monitor}.swift Tests/Checks.swift -o .build/checks
.build/checks
