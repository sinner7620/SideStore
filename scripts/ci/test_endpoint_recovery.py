#!/usr/bin/env python3
"""Compile the actual recovery coordinator against deterministic transport doubles.
No Apple accounts, networking, signing or device data are used.
"""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = (root / 'SideStore/Core/DeviceApi/MinimuxerWrapper.swift').read_text()
coordinator = source[source.index('@MainActor\nprivate enum RemoteEndpointPreparation'):source.index('public func ensureMinimuxerReady()')]
harness = r'''
import Foundation

enum OperationError: Error { case noDevice(reason: String) }
enum MinimuxerError: Error {
    case noDevice(String), notReachable(String), invalidPairing(String)
    var asOperationError: OperationError { .noDevice(reason: "transport failed") }
}
@MainActor final class ConnectionConfig {
    static let shared = ConnectionConfig()
    var useLocalVPN = false
}
@MainActor final class Gateway { var pairingFileType = "rppairing" }
@MainActor final class FakeMinimuxer { let gateway = Gateway() }
@MainActor let minimuxer = FakeMinimuxer()
@MainActor var remotePairingPortCache = 49152
@MainActor var probes = 0
@MainActor var failures = 0
@MainActor var invalidPairing = false
@MainActor var drift = false
@MainActor func syncMinimuxerBackendFromUserDefaults() {}
func debugLog(_ message: String) {}
@MainActor func bindConnectionConfig() async {
    probes += 1
    // Yield to make concurrent callers overlap deterministically.
    try? await Task.sleep(nanoseconds: 10_000_000)
    if drift { remotePairingPortCache = 64879 }
}
@MainActor func isMinimuxerReady() async -> Result<Bool, MinimuxerError> {
    if invalidPairing { return .failure(.invalidPairing("bad pairing")) }
    if probes <= failures { return .failure(.noDevice("DeviceEndpointNotInitialized")) }
    return .success(true)
}
'''
tests = r'''
@main struct RecoveryTests {
    @MainActor static func reset(_ count: Int = 0) {
        probes = 0; failures = count; invalidPairing = false; drift = false
        ConnectionConfig.shared.useLocalVPN = false
        precondition(RemoteEndpointPreparation.task == nil)
    }
    @MainActor static func main() async throws {
        reset()
        async let first: Void = prepareRemoteEndpointIfNeeded()
        async let second: Void = prepareRemoteEndpointIfNeeded()
        _ = try await (first, second)
        precondition(probes == 1, "concurrent refreshes must share recovery")
        reset(1)
        try await prepareRemoteEndpointIfNeeded()
        precondition(probes == 2, "transient startup failure must recover")
        reset(99)
        do { try await prepareRemoteEndpointIfNeeded(); fatalError("must fail") }
        catch { precondition(probes == 3, "retry budget must be finite") }
        // A failed task must not poison the next refresh.
        failures = 0
        try await prepareRemoteEndpointIfNeeded()
        precondition(probes == 4)
        reset(); invalidPairing = true
        do { try await prepareRemoteEndpointIfNeeded(); fatalError("must fail") }
        catch { precondition(probes == 1, "pairing failures must not be retried") }
        reset(); ConnectionConfig.shared.useLocalVPN = true
        try await prepareRemoteEndpointIfNeeded()
        precondition(probes == 0, "local VPN must retain its existing path")
        reset(); drift = true
        try await prepareRemoteEndpointIfNeeded()
        precondition(remotePairingPortCache == 64879, "discovery result must survive recovery")
        print("PASS: coalescing, transient recovery, bounded failure, retry after failure, pairing failure, LocalVPN bypass, discovered port")
    }
}
'''
with tempfile.TemporaryDirectory() as directory:
    path = Path(directory)
    (path / 'Recovery.swift').write_text(harness + coordinator + tests)
    subprocess.run(['swiftc', '-parse-as-library', str(path / 'Recovery.swift'), '-o', str(path / 'recovery-tests')], check=True)
    subprocess.run([str(path / 'recovery-tests')], check=True, timeout=20)
