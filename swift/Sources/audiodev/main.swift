// audiodev: list CoreAudio devices (rates, aggregates' make-up) and make or
// take away a multi-output device whose CLOCK is a device we name.
//   audiodev list
//   audiodev mkmulti NAME UID CLOCK_DEVICE_UID OTHER_UID...   (drift correction on the others)
//   audiodev drop UID
import CoreAudio
import Foundation

let sys = AudioObjectID(kAudioObjectSystemObject)

func addr(_ sel: AudioObjectPropertySelector, _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: sel, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func devices() -> [AudioDeviceID] {
    var a = addr(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(sys, &a, 0, nil, &size) == noErr else { return [] }
    var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(sys, &a, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

func cfProp(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector) -> AnyObject? {
    var a = addr(sel)
    guard AudioObjectHasProperty(id, &a) else { return nil }
    var ref: Unmanaged<AnyObject>? = nil
    var size = UInt32(MemoryLayout<Unmanaged<AnyObject>?>.size)
    let st = withUnsafeMutablePointer(to: &ref) { AudioObjectGetPropertyData(id, &a, 0, nil, &size, $0) }
    guard st == noErr, let r = ref else { return nil }
    return r.takeRetainedValue()
}

func rate(_ id: AudioObjectID) -> Double {
    var a = addr(kAudioDevicePropertyNominalSampleRate)
    var v: Float64 = 0
    var size = UInt32(MemoryLayout<Float64>.size)
    return AudioObjectGetPropertyData(id, &a, 0, nil, &size, &v) == noErr ? v : -1
}

func u32(_ id: AudioObjectID, _ sel: AudioObjectPropertySelector) -> UInt32 {
    var a = addr(sel)
    var v: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    return AudioObjectGetPropertyData(id, &a, 0, nil, &size, &v) == noErr ? v : 0
}

func channels(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> Int {
    var a = addr(kAudioDevicePropertyStreamConfiguration, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &a, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: 16)
    defer { raw.deallocate() }
    guard AudioObjectGetPropertyData(id, &a, 0, nil, &size, raw) == noErr else { return 0 }
    let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
    return list.reduce(0) { $0 + Int($1.mNumberChannels) }
}

func fourcc(_ v: UInt32) -> String {
    let b = [UInt8((v >> 24) & 255), UInt8((v >> 16) & 255), UInt8((v >> 8) & 255), UInt8(v & 255)]
    return String(bytes: b, encoding: .ascii) ?? String(v)
}

func findByUID(_ uid: String) -> AudioDeviceID? {
    devices().first { (cfProp($0, kAudioDevicePropertyDeviceUID) as? String) == uid }
}

let args = CommandLine.arguments
switch args.count > 1 ? args[1] : "list" {
case "list":
    for d in devices() {
        let name = (cfProp(d, kAudioObjectPropertyName) as? String) ?? "?"
        let uid = (cfProp(d, kAudioDevicePropertyDeviceUID) as? String) ?? "?"
        let tr = fourcc(u32(d, kAudioDevicePropertyTransportType))
        print("\(d)\t\(name)\trate=\(Int(rate(d)))\tin=\(channels(d, kAudioObjectPropertyScopeInput))\tout=\(channels(d, kAudioObjectPropertyScopeOutput))\ttransport=\(tr)\tuid=\(uid)")
        if let comp = cfProp(d, kAudioAggregateDevicePropertyComposition) as? [String: Any] {
            let main = comp["master"] ?? comp["main"] ?? "?"
            print("\t  stacked=\(comp["stacked"] ?? "?")  clock(main)=\(main)")
            if let subs = comp["subdevices"] as? [[String: Any]] {
                for s in subs { print("\t  sub uid=\(s["uid"] ?? "?")  drift=\(s["drift"] ?? "?")  name=\(s["name"] ?? "")") }
            }
        }
    }
case "mkmulti":
    guard args.count >= 6 else { print("usage: audiodev mkmulti NAME UID CLOCK_UID OTHER_UID..."); exit(2) }
    let name = args[2], uid = args[3], clock = args[4], others = Array(args[5...])
    if let old = findByUID(uid) {
        let st = AudioHardwareDestroyAggregateDevice(old)
        print("took away the old \(uid): status \(st)")
        Thread.sleep(forTimeInterval: 0.5)
    }
    var subs: [[String: Any]] = [["uid": clock]]
    for o in others { subs.append(["uid": o, "drift": 1]) }
    let desc: [String: Any] = ["name": name, "uid": uid, "subdevices": subs, "master": clock,
                               "stacked": 1, "private": 0]
    var newID: AudioDeviceID = 0
    let st = AudioHardwareCreateAggregateDevice(desc as CFDictionary, &newID)
    print("create \(name): status \(st) id \(newID)")
    exit(st == noErr ? 0 : 1)
case "drop":
    guard args.count >= 3, let d = findByUID(args[2]) else { print("no such uid"); exit(1) }
    let st = AudioHardwareDestroyAggregateDevice(d)
    print("took it away: status \(st)"); exit(st == noErr ? 0 : 1)
default:
    print("usage: audiodev list | mkmulti NAME UID CLOCK_UID OTHER_UID... | drop UID"); exit(2)
}
