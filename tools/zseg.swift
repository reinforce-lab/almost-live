// zseg: ScreenCaptureKit -> AVAssetWriter (HLS fMP4) segment recorder for time-shift viewing.
// usage: zseg <tsdir> --until <unix-epoch-seconds> [--seg 4] [--kf 2] [--fps 15] [--vbr 1800000]
//   writes <tsdir>/session.json (once, t0 shared across restarts),
//          <tsdir>/runNN/init.mp4 and runNN/sSSSSSS_tTTTTTTTTTT_dDDDDD.m4s  (t,d in ms of media time)
//   SIGINT/SIGTERM or reaching --until: flush last segment, write <tsdir>/ENDED, exit 0.
//   Any capture/writer error: exit non-zero WITHOUT ENDED (zseg-run.sh restarts into a new run dir).
// Media time t = host-clock PTS - t0_host. Samples are retimed so that tfdt == t.
import Foundation
import ScreenCaptureKit
import AVFoundation
import CoreMedia
import UniformTypeIdentifiers

setvbuf(stdout, nil, _IOLBF, 0)
func log(_ s: String) {
  let f = DateFormatter(); f.dateFormat = "HH:mm:ss.SSS"
  print("[\(f.string(from: Date()))] \(s)")
}
func die(_ code: Int32, _ s: String) -> Never { log("FATAL(\(code)): \(s)"); exit(code) }

// ---------- args ----------
var argv = Array(CommandLine.arguments.dropFirst())
guard let tsPath = argv.first, !tsPath.hasPrefix("--") else { die(2, "usage: zseg <tsdir> --until <epoch> [--seg 4] [--kf 2] [--fps 15] [--vbr 1800000]") }
argv.removeFirst()
var opts: [String: String] = [:]
var i = 0
while i < argv.count { if argv[i].hasPrefix("--"), i + 1 < argv.count { opts[String(argv[i].dropFirst(2))] = argv[i + 1]; i += 2 } else { die(2, "bad arg \(argv[i])") } }
guard let untilEpoch = Double(opts["until"] ?? "") else { die(2, "--until <epoch> required") }
let segSec = Double(opts["seg"] ?? "4")!
let kfSec = Double(opts["kf"] ?? "2")!
let fps = Int32(opts["fps"] ?? "15")!
let vbr = Int(opts["vbr"] ?? "1800000")!
let tsDir = URL(fileURLWithPath: tsPath)
let fm = FileManager.default
try? fm.createDirectory(at: tsDir, withIntermediateDirectories: true)
if Date().timeIntervalSince1970 >= untilEpoch { die(9, "--until already passed") }

// ---------- run dir & sequence continuation ----------
let existing = (try? fm.contentsOfDirectory(atPath: tsDir.path)) ?? []
let runNums = existing.compactMap { $0.hasPrefix("run") ? Int($0.dropFirst(3)) : nil }
let runNo = (runNums.max() ?? 0) + 1
var nextSeq = 0
for r in runNums {
  for f in (try? fm.contentsOfDirectory(atPath: tsDir.appendingPathComponent(String(format: "run%02d", r)).path)) ?? [] {
    if f.hasPrefix("s"), f.hasSuffix(".m4s"), let n = Int(f.dropFirst(1).prefix(6)) { nextSeq = max(nextSeq, n + 1) }
  }
}
let runDir = tsDir.appendingPathComponent(String(format: "run%02d", runNo))
try! fm.createDirectory(at: runDir, withIntermediateDirectories: true)
let sessionURL = tsDir.appendingPathComponent("session.json")
var t0Host: Double? = nil
if let d = try? Data(contentsOf: sessionURL), let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any], let h = j["t0_host"] as? Double { t0Host = h }
log("run\(String(format: "%02d", runNo)) start, nextSeq=\(nextSeq), t0_host=\(t0Host.map { String($0) } ?? "new"), until=\(untilEpoch)")

func hostNow() -> Double { CMClockGetTime(CMClockGetHostTimeClock()).seconds }
func atomicWrite(_ data: Data, _ url: URL) throws {
  let tmp = url.deletingLastPathComponent().appendingPathComponent(".tmp-" + url.lastPathComponent)
  try data.write(to: tmp)
  if fm.fileExists(atPath: url.path) { try fm.removeItem(at: url) }
  try fm.moveItem(at: tmp, to: url)
}

// ---------- recorder ----------
final class Seg: NSObject, SCStreamDelegate, SCStreamOutput, AVAssetWriterDelegate {
  let q = DispatchQueue(label: "zseg.writer")   // all writer access is serialized here
  var stream: SCStream?
  var writer: AVAssetWriter!
  var vIn: AVAssetWriterInput!
  var aIn: AVAssetWriterInput!
  var adaptor: AVAssetWriterInputPixelBufferAdaptor!
  var started = false, finishing = false
  var lastPB: CVPixelBuffer?
  var lastVPTS = -1.0          // media time of last appended video frame
  var lastRealVHost = 0.0      // host time when last real frame arrived
  var aNext: Double? = nil     // media time where next audio sample is expected
  var aFmt: CMAudioFormatDescription?
  var stats = (vReal: 0, vDup: 0, aBuf: 0, aFill: 0.0, aDrop: 0, segs: 0)
  let width: Int, height: Int

  init(width: Int, height: Int) { self.width = width; self.height = height; super.init() }

  func setupWriter(startMedia: Double) {
    let w = AVAssetWriter(contentType: UTType(AVFileType.mp4.rawValue)!)
    w.outputFileTypeProfile = .mpeg4AppleHLS
    w.preferredOutputSegmentInterval = CMTime(seconds: segSec, preferredTimescale: 1000)
    w.initialSegmentStartTime = CMTime(seconds: startMedia, preferredTimescale: 90000)
    w.delegate = self
    let v = AVAssetWriterInput(mediaType: .video, outputSettings: [
      AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
      AVVideoCompressionPropertiesKey: [
        AVVideoAverageBitRateKey: vbr, AVVideoMaxKeyFrameIntervalDurationKey: kfSec,
        AVVideoMaxKeyFrameIntervalKey: Int(Double(fps) * kfSec), AVVideoAllowFrameReorderingKey: false,
        AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel, AVVideoExpectedSourceFrameRateKey: fps,
      ] as [String: Any]])
    v.expectsMediaDataInRealTime = true
    v.mediaTimeScale = 90000
    let a = AVAssetWriterInput(mediaType: .audio, outputSettings: [
      AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48000, AVNumberOfChannelsKey: 2, AVEncoderBitRateKey: 128000])
    a.expectsMediaDataInRealTime = true
    guard w.canAdd(v), w.canAdd(a) else { die(20, "cannot add inputs") }
    w.add(v); w.add(a)
    adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: v, sourcePixelBufferAttributes: nil)
    guard w.startWriting() else { die(21, "startWriting: \(String(describing: w.error))") }
    w.startSession(atSourceTime: CMTime(seconds: startMedia, preferredTimescale: 90000))
    writer = w; vIn = v; aIn = a
  }

  // ---- AVAssetWriterDelegate: segments ----
  func assetWriter(_ w: AVAssetWriter, didOutputSegmentData data: Data, segmentType: AVAssetSegmentType, segmentReport: AVAssetSegmentReport?) {
    do {
      if segmentType == .initialization {
        try atomicWrite(data, runDir.appendingPathComponent("init.mp4")); log("init.mp4 \(data.count)B"); return
      }
      let reps = segmentReport?.trackReports ?? []
      let r = reps.first(where: { $0.mediaType == .video }) ?? reps.first
      let t = r?.earliestPresentationTimeStamp.seconds ?? -1
      let d = r?.duration.seconds ?? -1
      guard t >= 0, d > 0 else { die(22, "segment without timing report") }
      let name = String(format: "s%06d_t%010d_d%05d.m4s", nextSeq, Int((t * 1000).rounded()), Int((d * 1000).rounded()))
      try atomicWrite(data, runDir.appendingPathComponent(name))
      nextSeq += 1; stats.segs += 1
      let au = reps.first(where: { $0.mediaType == .audio })
      log(String(format: "seg %@ %dB a=%.3f+%.3f | vReal=%d vDup=%d aBuf=%d aFill=%.2fs aDrop=%d",
                 name, data.count, au?.earliestPresentationTimeStamp.seconds ?? -1, au?.duration.seconds ?? -1,
                 stats.vReal, stats.vDup, stats.aBuf, stats.aFill, stats.aDrop))
    } catch { die(23, "write segment: \(error)") }
  }

  // ---- SCK output ----
  func stream(_ s: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
    guard sb.isValid else { return }
    if type == .screen {
      guard let att = (CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]])?.first,
            let raw = att[.status] as? Int, SCFrameStatus(rawValue: raw) == .complete,
            let pb = CMSampleBufferGetImageBuffer(sb) else { return }
      let pts = sb.presentationTimeStamp.seconds
      q.async { self.video(pb, hostPTS: pts, dup: false) }
    } else if type == .audio {
      q.async { self.audio(sb) }
    }
  }
  func stream(_ s: SCStream, didStopWithError e: Error) { die(3, "stream stopped: \(e)") }

  func ensureStarted(hostPTS: Double) {
    if started { return }
    if t0Host == nil {
      t0Host = hostPTS
      let wall = Date().addingTimeInterval(-(hostNow() - hostPTS))
      let iso = ISO8601DateFormatter(); iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]; iso.timeZone = TimeZone(identifier: "Asia/Tokyo")
      let j: [String: Any] = ["t0_host": hostPTS, "t0_wall_epoch": wall.timeIntervalSince1970, "t0_wall_iso": iso.string(from: wall),
                              "seg_sec": segSec, "kf_sec": kfSec, "fps": fps, "width": width, "height": height, "version": 1]
      try! atomicWrite(try! JSONSerialization.data(withJSONObject: j, options: [.prettyPrinted, .sortedKeys]), sessionURL)
      log("session.json written t0=\(iso.string(from: wall))")
    }
    setupWriter(startMedia: hostPTS - t0Host!)
    started = true
    log(String(format: "writer started at media t=%.3f", hostPTS - t0Host!))
  }

  func video(_ pb: CVPixelBuffer, hostPTS: Double, dup: Bool) {
    if finishing { return }
    ensureStarted(hostPTS: hostPTS)
    let m = hostPTS - t0Host!
    if m <= lastVPTS + 0.001 { return }
    guard vIn.isReadyForMoreMediaData else { return }
    if !adaptor.append(pb, withPresentationTime: CMTime(seconds: m, preferredTimescale: 90000)) {
      die(24, "video append failed: \(String(describing: writer.error))")
    }
    lastVPTS = m; lastPB = pb
    if dup { stats.vDup += 1 } else { stats.vReal += 1; lastRealVHost = hostNow() }
  }

  func makeSilence(frames: Int, atMedia m: Double) -> CMSampleBuffer? {
    if aFmt == nil {
      var asbd = AudioStreamBasicDescription(mSampleRate: 48000, mFormatID: kAudioFormatLinearPCM,
        mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
        mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4, mChannelsPerFrame: 2, mBitsPerChannel: 32, mReserved: 0)
      CMAudioFormatDescriptionCreate(allocator: nil, asbd: &asbd, layoutSize: 0, layout: nil, magicCookieSize: 0, magicCookie: nil, extensions: nil, formatDescriptionOut: &aFmt)
    }
    let bytes = frames * 4 * 2
    var bb: CMBlockBuffer?
    guard CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: bytes, blockAllocator: nil, customBlockSource: nil,
                                             offsetToData: 0, dataLength: bytes, flags: kCMBlockBufferAssureMemoryNowFlag, blockBufferOut: &bb) == noErr, let bb else { return nil }
    CMBlockBufferFillDataBytes(with: 0, blockBuffer: bb, offsetIntoDestination: 0, dataLength: bytes)
    var out: CMSampleBuffer?
    CMAudioSampleBufferCreateReadyWithPacketDescriptions(allocator: nil, dataBuffer: bb, formatDescription: aFmt!, sampleCount: frames,
      presentationTimeStamp: CMTime(value: CMTimeValue((m * 48000).rounded()), timescale: 48000), packetDescriptions: nil, sampleBufferOut: &out)
    return out
  }

  func appendAudio(_ sb: CMSampleBuffer) -> Bool {
    guard aIn.isReadyForMoreMediaData else { stats.aDrop += 1; return false }
    if !aIn.append(sb) { die(25, "audio append failed: \(String(describing: writer.error))") }
    return true
  }

  // fill silence from aNext up to media time `upto`, in <=0.5s chunks
  func fillSilence(upto: Double) {
    guard var n = aNext else { return }
    while upto - n > 0.02 {
      let frames = Int((min(0.5, upto - n) * 48000).rounded())
      guard frames > 0, let s = makeSilence(frames: frames, atMedia: n) else { break }
      if !appendAudio(s) { break }
      stats.aFill += Double(frames) / 48000; n += Double(frames) / 48000
    }
    aNext = n
  }

  func audio(_ sb: CMSampleBuffer) {
    if finishing || !started { return }
    let m = sb.presentationTimeStamp.seconds - t0Host!
    let frames = CMSampleBufferGetNumSamples(sb)
    let dur = Double(frames) / 48000
    if m < (writerStartMedia ?? m) { return }
    if aFmt == nil { aFmt = CMSampleBufferGetFormatDescription(sb) }
    if let n = aNext {
      if m < n - 0.010 { stats.aDrop += 1; return }        // overlaps what we already wrote (e.g. silence fill)
      if m > n + 0.050 { fillSilence(upto: m) }             // gap -> silence
    }
    // retime to media time
    var timing = CMSampleTimingInfo(duration: CMTime(value: 1, timescale: 48000),
                                    presentationTimeStamp: CMTime(value: CMTimeValue((max(m, aNext ?? m) * 48000).rounded()), timescale: 48000),
                                    decodeTimeStamp: .invalid)
    var out: CMSampleBuffer?
    CMSampleBufferCreateCopyWithNewTiming(allocator: nil, sampleBuffer: sb, sampleTimingEntryCount: 1, sampleTimingArray: &timing, sampleBufferOut: &out)
    guard let out else { return }
    if appendAudio(out) { stats.aBuf += 1; aNext = max(m, aNext ?? m) + dur }
  }
  var writerStartMedia: Double? { started ? writer.initialSegmentStartTime.seconds : nil }

  // every frame interval: repeat last frame if the screen is static, and fill audio silence if SCK sends none
  func tick() {
    q.async {
      guard self.started, !self.finishing else { return }
      let nowM = hostNow() - t0Host!
      if let pb = self.lastPB, nowM - self.lastVPTS > 2.0 / Double(fps) { self.video(pb, hostPTS: nowM + t0Host!, dup: true) }
      if self.aNext == nil, nowM - (self.writerStartMedia ?? nowM) > 1.0 { self.aNext = self.writerStartMedia }
      if let n = self.aNext, nowM - n > 1.5 { self.fillSilence(upto: nowM - 1.0) }
    }
  }

  func finish(_ done: @escaping () -> Void) {
    q.async {
      if self.finishing { return }; self.finishing = true
      guard self.started else { done(); return }
      self.vIn.markAsFinished(); self.aIn.markAsFinished()
      self.writer.finishWriting {
        log("finishWriting status=\(self.writer.status.rawValue) err=\(String(describing: self.writer.error)) segs=\(self.stats.segs)")
        done()
      }
    }
  }
}

// ---------- main ----------
let activity = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleSystemSleepDisabled, .latencyCritical], reason: "zseg recording")
var seg: Seg!
var stopping = false
var keepAlive: [AnyObject] = []   // DispatchSources must be retained for the process lifetime
func stopAll(reason: String) {
  if stopping { return }; stopping = true
  log("stopping: \(reason)")
  DispatchQueue.main.asyncAfter(deadline: .now() + 15) { die(5, "finalize timeout") }
  let finish = {
    seg.finish {
      try? Data("\(Date().timeIntervalSince1970) \(reason)\n".utf8).write(to: tsDir.appendingPathComponent("ENDED"))
      log("ENDED written"); exit(0)
    }
  }
  if let s = seg?.stream { s.stopCapture { _ in finish() } } else { finish() }
}
for sig in [SIGINT, SIGTERM] {
  signal(sig, SIG_IGN)
  let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
  src.setEventHandler { stopAll(reason: "signal \(sig)") }
  src.resume(); keepAlive.append(src)
}

Task {
  do {
    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    let mainID = CGMainDisplayID()
    guard let display = content.displays.first(where: { $0.displayID == mainID }) ?? content.displays.first else { die(6, "no display") }
    seg = Seg(width: display.width & ~1, height: display.height & ~1)
    let filter = SCContentFilter(display: display, excludingWindows: [])
    let cfg = SCStreamConfiguration()
    cfg.width = display.width & ~1; cfg.height = display.height & ~1
    cfg.minimumFrameInterval = CMTime(value: 1, timescale: fps)
    cfg.queueDepth = 8
    cfg.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
    cfg.capturesAudio = true; cfg.excludesCurrentProcessAudio = true
    cfg.sampleRate = 48000; cfg.channelCount = 2; cfg.showsCursor = true
    let s = SCStream(filter: filter, configuration: cfg, delegate: seg)
    try s.addStreamOutput(seg, type: .screen, sampleHandlerQueue: DispatchQueue(label: "zseg.v"))
    try s.addStreamOutput(seg, type: .audio, sampleHandlerQueue: DispatchQueue(label: "zseg.a"))
    seg.stream = s
    try await s.startCapture()
    log("capturing display \(display.displayID) \(cfg.width)x\(cfg.height) @\(fps)fps seg=\(segSec)s kf=\(kfSec)s -> \(runDir.path)")
    DispatchQueue.main.async {
      let t = DispatchSource.makeTimerSource(queue: .main)
      t.schedule(deadline: .now() + 0.25, repeating: 1.0 / Double(fps), leeway: .milliseconds(10))
      var lastHeartbeat = Date()
      t.setEventHandler {
        if Date().timeIntervalSince1970 >= untilEpoch { stopAll(reason: "until reached"); return }
        seg.tick()
        if Date().timeIntervalSince(lastHeartbeat) > 60 { lastHeartbeat = Date()
          if seg.started && hostNow() - seg.lastRealVHost > 600 { log("note: no real frame for 10min (static screen?)") } }
      }
      t.resume(); keepAlive.append(t)
    }
  } catch { die(1, "start: \(error)") }
}
_ = activity
dispatchMain()
