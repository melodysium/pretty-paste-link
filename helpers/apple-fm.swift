// On-device label prediction with Apple's Foundation Models (macOS 26+, Apple Intelligence on).
// stdin : {"system": "...", "user": "...", "max_tokens": 40, "temperature": 0.2}
// stdout: the model's text. Exit 2 = model unavailable, 1 = other failure.
import Foundation
import FoundationModels

struct Input: Decodable {
    let system: String
    let user: String
    let max_tokens: Int?
    let temperature: Double?
}

let data = FileHandle.standardInput.readDataToEndOfFile()
guard let input = try? JSONDecoder().decode(Input.self, from: data) else {
    FileHandle.standardError.write(Data("bad input json\n".utf8))
    exit(1)
}

let model = SystemLanguageModel.default
guard case .available = model.availability else {
    FileHandle.standardError.write(Data("model unavailable: \(model.availability)\n".utf8))
    exit(2)
}

do {
    let session = LanguageModelSession(instructions: input.system)
    var options = GenerationOptions()
    if let t = input.temperature { options.temperature = t }
    if let m = input.max_tokens { options.maximumResponseTokens = m }
    let response = try await session.respond(to: input.user, options: options)
    print(response.content)
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
