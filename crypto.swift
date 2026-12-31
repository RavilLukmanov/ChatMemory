import Foundation
import CryptoKit

struct Request: Decodable {
    let op: String
    let key: String
    let nonce: String
    let data: String
    let aad: String
}
while let line = readLine() {
    do {
        let r = try JSONDecoder().decode(Request.self, from: Data(line.utf8))
        guard let key = Data(base64Encoded:r.key), key.count == 32,
              let nonce = Data(base64Encoded:r.nonce), nonce.count == 12,
              let data = Data(base64Encoded:r.data),
              let aad = Data(base64Encoded:r.aad) else {
            print("ERROR"); continue
        }
        let k = SymmetricKey(data:key)
        let n = try AES.GCM.Nonce(data:nonce)
        if r.op == "encrypt" {
            let sealed = try AES.GCM.seal(data, using:k, nonce:n, authenticating:aad)
            print((sealed.ciphertext + sealed.tag).base64EncodedString())
        } else if r.op == "decrypt" && data.count >= 16 {
            let sealed = try AES.GCM.SealedBox(nonce:n,ciphertext:data.dropLast(16),tag:data.suffix(16))
            print(try AES.GCM.open(sealed,using:k,authenticating:aad).base64EncodedString())
        } else { print("ERROR") }
    } catch { print("ERROR") }
    fflush(stdout)
}
