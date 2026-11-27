import AppKit
import Foundation
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

let arguments = CommandLine.arguments
guard arguments.count >= 2 else {
    fail("usage: macos_ocr.swift IMAGE [language,language]")
}
let imageURL = URL(fileURLWithPath: arguments[1])
guard let source = NSImage(contentsOf: imageURL) else {
    fail("cannot decode image: \(imageURL.path)")
}
var imageRect = NSRect(origin: .zero, size: source.size)
guard let image = source.cgImage(forProposedRect: &imageRect, context: nil, hints: nil) else {
    fail("cannot create CGImage: \(imageURL.path)")
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
request.revision = VNRecognizeTextRequestRevision3
var selectedLanguages: [String] = []
do {
    let supported = try VNRecognizeTextRequest.supportedRecognitionLanguages(for: .accurate, revision: VNRecognizeTextRequestRevision3)
    let requested = arguments.count >= 3 ? arguments[2].split(separator: ",").map(String.init) : ["zh-Hans", "en-US", "ja-JP"]
    selectedLanguages = requested.filter { supported.contains($0) }
    if !selectedLanguages.isEmpty {
        request.recognitionLanguages = selectedLanguages
    }
} catch {
    fail("cannot inspect OCR languages: \(error.localizedDescription)")
}
do {
    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
} catch {
    fail("OCR failed: \(error.localizedDescription)")
}
let lines = (request.results ?? []).compactMap { observation -> [String: Any]? in
    guard let candidate = observation.topCandidates(1).first else { return nil }
    let box = observation.boundingBox
    return [
        "text": candidate.string,
        "confidence": candidate.confidence,
        "bounding_box": ["x": box.origin.x, "y": box.origin.y, "width": box.size.width, "height": box.size.height]
    ]
}
let payload: [String: Any] = [
    "engine": "macos-vision",
    "image": imageURL.path,
    "languages": selectedLanguages,
    "width": image.width,
    "height": image.height,
    "lines": lines,
    "text": lines.compactMap { $0["text"] as? String }.joined(separator: "\n")
]
do {
    let data = try JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys])
    guard let text = String(data: data, encoding: .utf8) else { fail("cannot encode OCR result") }
    print(text)
} catch {
    fail("cannot serialize OCR result: \(error.localizedDescription)")
}
