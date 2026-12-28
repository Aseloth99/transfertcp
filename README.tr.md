<div align="center">

# TransferTCP

**Bilgisayarlar arasında dosya, klasör ve metin gönderin; aynı ağda ya da başka bir şehirde. Hesap yok, bulut yok, boyut sınırı yok.**

![Lisans: MIT](https://img.shields.io/badge/lisans-MIT-blue)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6)
![Rust ile yazıldı](https://img.shields.io/badge/Rust%20ile%20yaz%C4%B1ld%C4%B1-B7410E?logo=rust&logoColor=white)
![Tauri 2](https://img.shields.io/badge/Tauri-2-24C8DB?logo=tauri&logoColor=white)
![Svelte 5](https://img.shields.io/badge/Svelte-5-FF3E00?logo=svelte&logoColor=white)
![Aktarım: TLS 1.3](https://img.shields.io/badge/aktar%C4%B1m-TLS%201.3-informational)

[English](README.md) | Türkçe

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light.webp">
  <img src="docs/images/transfertcp-dark.webp" alt="TransferTCP ana penceresi: solda cihazlar; sağda gönderme çubuğu, hız grafiği ve aktarımlar" width="860">
</picture>

</div>

TransferTCP bir Windows masaüstü uygulamasıdır. Aynı ağdaki iki bilgisayarda açın, birbirlerini bulurlar; bir dosyayı ya da
klasörü diğer bilgisayarın kartına bırakın, şifreli olarak doğrudan oraya gider. Telefonlar da yalnızca tarayıcılarıyla
katılabilir. Uygulama sistem tepsisinde durur ve Windows ile başlayabilir.

2. sürüm Rust ile baştan yazıldı (Tauri 2, Svelte 5 arayüz). 1. sürümün ayarlarını, tanınan cihazlarını ve geçmişini korur;
1. sürüm çalıştıran bilgisayarlarla da dosya alıp vermeye devam eder.

## Öne Çıkanlar

- **Karta bırakın, gitsin.** Cihazlar kendiliğinden görünür; dosya ya da klasörü birinin üstüne bırakın, yola çıkar. Ctrl ya da
  Shift ile birkaç cihaz seçin, aynı dosyalar hepsine gider.
- **Hiçbir şey baştan başlamaz.** Yarıda kalan aktarım cihazı bekler ve durduğu bayttan sürer; iki bilgisayar da yeniden
  başlatılmış olsa bile. SHA-256, gelenin gönderilenle aynı olduğunu doğrular.
- **Hız bir bakışta.** Son bir dakikanın iki yönlü canlı grafiği, kalan süre ve kalan boyut.
- **Başka ağdaki bilgisayar da listede.** İki bilgisayarı bir kodla bir kez eşleştirin (evdeki ile okuldaki gibi); sonra hangi
  ağda olurlarsa olsunlar birbirlerini kendiliğinden bulurlar ve dosyalar birinden öbürüne doğrudan, şifreli gider.
- **Klasör Eşitleme.** Bir klasörü başka bir bilgisayarda güncel tutun: yeni ve değişen dosyalar kendiliğinden gider, tek
  yönlüdür, karşı tarafta hiçbir şey silinmez.
- **Telefonla Paylaş.** Karekodu okutun, telefonda bir sayfa açılır, uygulama gerekmez: fotoğrafları bilgisayara gönderin,
  bilgisayardan dosya alın, iki yönde metin ve bağlantı geçirin.
- **Ctrl+V gönderir.** Dosya Gezgini'nde kopyalanan dosyalar, bir ekran görüntüsü ya da panodaki metin: yapıştırın, cihazı seçin,
  tamam.
- **Şifreli ve karar sizin.** 2. sürüm kullanan iki bilgisayar arasında kuantum sonrası anahtar değişimli TLS 1.3; iki taraf
  da kim olduğunu kanıtlar. Hiçbir şey yazılmadan önce kimin hangi dosyaları, ne kadar gönderdiğini görürsünüz; tanıdığınız
  cihazlar sormadan kabul edilebilir.
- **İki tasarım**, Neumorfik ve Cam; ikisi de açık, koyu ya da sistem temasında, on renkle. Türkçe ve İngilizce arayüz.
- Betikler ve yapay zekâ araçları için **komut satırı** (`--cli`, JSON Lines).

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-cam.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-cam.webp">
  <img src="docs/images/transfertcp-dark-cam.webp" alt="Cam tasarımı" width="860">
</picture>
</div>

## Özellikler

### Gönderme

| | |
|---|---|
| Alıcılar | Cihaza bir tıklama onu gönderme çubuğunun alıcısı yapar; Ctrl+tık, Shift+tık ya da Ctrl+A birkaçını seçer. Çevrimdışı bir cihaz da seçilebilir: gönderdikleriniz bekler, cihaz gelince kendiliğinden gider. |
| Dosya ve klasörler | Bir cihazın üstüne ya da pencerenin herhangi bir yerine sürükleyin, **Dosya** ve **Klasör** düğmelerini kullanın, Ctrl+V ile yapıştırın ya da Dosya Gezgini'nin sağ tık menüsündeki **TransferTCP ile Gönder**'i kullanın (Ayarlar → Genel, varsayılan kapalı). Klasörler iç yapısını korur. |
| Metinler | 100.000 karaktere kadar. Diğer bilgisayarda **Kopyala** düğmesiyle açılır (içinde bağlantı varsa **Bağlantıyı Aç** ile). |
| Denetim | Tek bir aktarımı ya da hepsini duraklatın, sürdürün, iptal edin. Aynı anda bir ile on arası dosya, gerisi sırada bekler. Hız sınırı gönderilen ve alınan her şey için ortaktır. |

### Alma

| | |
|---|---|
| Tek soru | Bir gönderim tek soru olarak gelir: gönderen, kimliğinin kanıtlanıp kanıtlanmadığı, dosyalar, klasörler ve toplam boyut. Evet, yalnızca listede yazanları içeri alır. Yanıtlanmayan soru iki dakika sonra reddedilir. |
| Tanınan cihazlar | **Bu cihazdan hep kabul et**, kimliği kanıtlanmış bir cihaz için soruları bitirir. Ayarlar → Güvenlik tanınan cihazları listeler; oradan kaldırabilirsiniz. |
| Diskte güvenli | Dosyalar geçici bir adla gelir, kendi adlarını ancak tamamlanınca ve SHA-256 özetleri tutunca alır. *Tamamlandı · doğrulandı* yazısına tıklamak özeti kopyalar. İndirme klasöründen çıkmaya çalışan adlar temizlenir. |

### Telefonla Paylaş

Cihazların altındaki kart yerel ağda bir sayfa açar. Telefon ona karekodla ya da adres ve altı haneli kodla ulaşır. Sayfada telefon
fotoğraf ve dosya gönderir, sizin koyduklarınızı alır (klasörler tek .zip olarak gelir) ve bilgisayarla metin alıp verir. Adres
uzun, rastgele bir anahtar taşır; on yanlış kod, kodu geçersiz kılar; paylaşım bir saat kullanılmazsa kendiliğinden biter.
Telefon tarayıcıları **şifresiz** bağlanır, çünkü hiçbir tarayıcı ev ağındaki bir sertifikaya güvenmez; güvendiğiniz ağlarda
kullanın.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-telefon.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-telefon.webp">
  <img src="docs/images/transfertcp-dark-telefon.webp" alt="Telefonla Paylaş: karekod, adımlar ve telefona konan dosyalar" width="860">
</picture>
</div>

### Başka ağdaki bilgisayarlar

Cihaz listesinin üstündeki **+** ile **Başka Ağdan** sekmesini açın. Bir bilgisayar altı karakterlik bir kod gösterir
(`K7Q-F29` gibi), kod öbüründe yazılır; kod bir kez, en çok 24 saat ve onu gösteren bilgisayarda TransferTCP açıkken geçerlidir, üç
yanlış denemede de biter. Kodun kendisi iki bilgisayardan dışarı çıkmaz (CPace, parolayla doğrulanan anahtar değişimi); kısa olması
kimseye fırsat vermez. Bundan sonra cihaz iki tarafta da
listede durur (*Uzakta · doğrudan bağlı*) ve onunla her şey aynı ağdaki gibi çalışır: dosyalar, klasörler, metinler, klasör eşitleme.

- **Öbür bilgisayar da benim** açıksa ondan gelenler sorulmadan kabul edilir (başında kimsenin olmadığı bilgisayar için); iki tarafta da
  açıksa sunucu üzerinden aktarma anahtarınız öbürüne kendiliğinden geçer.
- İki program birbirini herkese açık [ntfy.sh](https://ntfy.sh) sunucusuna bırakılan şifreli notlarla bulur. O sunucuya dosya ve ad
  gitmez; rastgele adlı bir konu, şifreli kısa notlar ve her web sitesi gibi bağlanan adresi görür. Kendi dış adresini öğrenmek için
  her program ayrıca herkese açık STUN sunucularına sorar.
- Bağlantı iki yönlendiriciden doğrudan açılır (UDP). Bazı kurum ağları buna izin vermez; pencere bunu ve ne yapılabileceğini söyler.
  Böyle ağlar için, yalnızca anahtarı olan bilgisayarlara açık bir yol daha vardır: yazarın kendi sunucusu üzerinden (Ayarlar →
  Güvenlik). Tünel aynıdır: bir bilgisayardan öbürüne şifreli; sunucu kapalı paketleri geçirir, hiçbir şey saklamaz. Anahtar
  yazılmadıkça program o sunucuya hiç bağlanmaz.
- Ayarlar → Güvenlik eşleştirilen cihazları listeler; oradan bitirebilir ya da hepsini bir anahtarla kapatabilirsiniz. Hiç cihaz
  eşleştirmeyen birinin programı bu sunucuların hiçbirine bağlanmaz.

### Klasör Eşitleme

Bir klasör ve bir cihaz seçin: yeni ya da değişmiş ne varsa, siz kaydettikten birkaç saniye sonra kendiliğinden oraya gider; cihaz
kapalıyken kaçan ne varsa cihaz gelince gider. Tek yönlüdür, yalnızca ekler ve yeniler; bu tarafta bir dosyayı silmek diğer
tarafta hiçbir şey silmez. İki bilgisayarda da 2. sürüm ve açık şifreleme gerekir.

### Uygulama

| | |
|---|---|
| Geçmiş | Gönderilen ve alınan her şey, günlere göre; arama metinlerin içine de bakar. |
| Tepsi | Pencereyi kapatmak uygulamayı tepside, almaya hazır tutar. |
| Bildirimler | Pencere kapalıyken gelenler ve bütün sorular. |
| Tek örnek | İkinci bir kopya açmak ilkinin penceresini öne getirir. |
| Ayarlar | Genel, Aktarım, Güvenlik, Güncellemeler ve Hakkında; her değişiklik hemen kaydedilir, bir düğme varsayılanları geri getirir. |

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-gecmis.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-gecmis.webp">
  <img src="docs/images/transfertcp-dark-gecmis.webp" alt="Günlere göre geçmiş" width="860">
</picture>
</div>

## Kurulum

**Resmî sürüm.** `TransferTCP.exe` dosyasını iki bilgisayara da [macik.com.tr](https://macik.com.tr) adresinden indirin. Tek dosyadır,
kurulum gerekmez. Windows Güvenlik Duvarı ilk açılışta sorarsa **özel ağlarda** erişime izin verin. Güncellemelerin yerine
geçebilmesi için yazabildiğiniz bir klasöre koyun (örneğin Masaüstü). Microsoft Edge WebView2 Runtime gerekir; Windows 11'de ve
güncel Windows 10'da vardır.

Her [GitHub sürümünde](https://github.com/Aseloth99/transfertcp/releases/latest) bu deponun o etiketteki kaynağından derlenmiş bir
exe de bulunur. Güncellemelerini resmî sürümle aynı yerden alır.

**Katılımsız kurulum:** aynı exe `TransferTCP-Katılımsız.exe` adıyla kaydedilirse (içinde "Katılımsız" ya da "Katilimsiz" geçen her ad
olur) açıldığında geçerli kullanıcı için soru sormadan ve yönetici izni istemeden kurulur: `%LOCALAPPDATA%\Programs\TransferTCP`
klasörüne gider, Başlat menüsüne ve masaüstüne kısayol, Ayarlar > Uygulamalar'a kayıt ekler; oradan (ya da
`TransferTCP.exe --kaldir` ile, sessizce `--sessiz` ekleyerek) kaldırılır. Başka her adla taşınabilir uygulama olarak çalışır.

Neyin nerede durduğu:

| Ne | Nerede |
|---|---|
| Ayarlar | `%APPDATA%\TransferTCP\config.json` (1. sürümle aynı dosya) |
| Bu bilgisayarın kimliği | `%LOCALAPPDATA%\TransferTCP\certs\` |
| Tanınan cihazlar | `%LOCALAPPDATA%\TransferTCP\trusted_devices.json` |
| Başka ağdaki eşleştirilmiş cihazlar | `%LOCALAPPDATA%\TransferTCP\remote_devices.json` (anahtarları Windows hesabınızla korunur) |
| Sunucu üzerinden aktarmanın anahtarı | `%LOCALAPPDATA%\TransferTCP\remote_relay.json` (Windows hesabınızla korunur; yalnızca yazdıysanız) |
| Geçmiş, klasör eşitlemeleri, bekleyen gönderimler | `%LOCALAPPDATA%\TransferTCP\transfertcp.db` |
| Günlük | `%LOCALAPPDATA%\TransferTCP\logs\` (dosya içeriği ve metin asla yazılmaz) |
| Güncellemeden sonra önceki sürüm | `%LOCALAPPDATA%\TransferTCP\update\`, yenisi bir dakika çalışana kadar |

### Pencerenin klavye kısayolları

| Tuşlar | İşlem |
|---|---|
| `Ctrl+O`, `Ctrl+Shift+O` | Dosya gönder, klasör gönder |
| `Ctrl+T` | Metin gönder |
| `Ctrl+V` | Kopyalananı gönder |
| `Ctrl+A` | Çevrimiçi bütün cihazları seç |
| `Ctrl+F` | Geçmişte ara |
| `Ctrl+,` | Ayarlar |
| `Ctrl+Q` | Çıkış (pencereyi kapatmak yalnızca gizler) |

## Ağ ve güvenlik

| | |
|---|---|
| Portlar | Aktarım için TCP 38520 (Ayarlar → Aktarım), cihazları bulmak için UDP 38521 (doluysa 38522 ya da 38523), paylaşım açıkken telefonun sayfası için bir TCP portu. İnternet üzerinden eşleşen cihazlar için yalnızca giden trafik: ntfy.sh'ye HTTPS (buluşma noktası), dış adresi öğrenmek için STUN ve doğrudan karşı bilgisayara UDP. |
| Şifreleme | [rustls](https://github.com/rustls/rustls) ve aws-lc-rs ile TLS 1.3. 2. sürüm kullanan iki bilgisayar arasında anahtar değişimi X25519MLKEM768'dir; bugün kaydedilenin ileride kuantum bilgisayarla çözülmesine karşı da korur. |
| Kimlik | Her kurulum ilk açılışta kendi sertifikasını üretir. İki taraf da kendininkini gösterir ve ilk kabul edilen ya da onaylanan aktarımla hatırlanır; bundan sonra kimse o cihazın yerine geçemez. Değişen bir sertifika, diğer taraftaki **Bu Bilgisayarın Kimlik Kodu** ile karşılaştırabileceğiniz bir kodla sorulur. |
| Başka ağdaki cihazlar | 80 bitlik bir kod iki bilgisayarı tanıştırır, sonra 32 baytlık ortak bir sır kalır. İki programın arasında o sırrı bilen iki ucun birbirine kanıtladığı bir QUIC tüneli (TLS 1.3) vardır; içinden, sertifikaların denetlendiği olağan şifreli aktarım geçer. |
| Sınırlar | Tek adresten gelen istekler sınırlıdır, reddedilen cihaz hemen yeniden soramaz; dışarıdan gelen adlar, boyutlar ve yollar kullanılmadan önce denetlenir. |

Ev ağında sertifika makamı yoktur: ilk tanışma sizin evet'inize dayanır. Eski cihazlar için **Aktarımları Şifrele** kapatılabilir; o
zaman ağdaki herkes gönderileni okuyabilir ve klasör eşitleme kullanılamaz. Burada açık, öbür bilgisayarda kapalıysa şifresiz bir şey
gönderilmeden ya da alınmadan önce size sorulur; evet yanıtı, cihazın o anki adresi için kalıcı yapılabilir.

## Güncelleme ve duyurular

TransferTCP günde bir kez `https://macik.com.tr/api/updates/check` adresine yeni sürüm olup olmadığını sorar (Ayarlar → Güncellemeler'den
kapatabilir ya da oradaki **Güncellemeleri Denetle** ile hemen sorabilirsiniz). İstek uygulamanın adını ve sürümünü taşır, başka bir
şey taşımaz.

- İndirme adresi `https` olmalı ve `macik.com.tr`'ye ait olmalıdır; dosya bu işlemciye uygun bir Windows programı olmalı ve sunucunun
  gönderdiği SHA-256 özetiyle eşleşmelidir.
- Çalışan exe yerinde değiştirilir ve uygulama yeniden başlar. Yeni sürüm iki kez açılamazsa önceki sürüm geri gelir ve o sürüm bir
  daha önerilmez.
- **Güncellemeleri Otomatik Kur** açıkken (varsayılan) güncelleme, hiçbir şey aktarılmıyorken ve pencere kapalıyken kendiliğinden
  kurulur. Siz istemedikçe hiçbir güncelleme bir aktarımı kesmez.

Sunucu duyuru da gönderebilir: pencerenin üstünde tek satır düz metin; kapatınca bir daha gelmez.

## Komut satırı (betikler ve yapay zekâ için)

`TransferTCP.exe --cli <komut> [seçenekler]` bu bilgisayarın zaten güvendiği cihazlara dosya, klasör ve metin gönderir ve cihazları listeler; pencere açılmaz, tepsi simgesi, bildirim ve güncelleme denetimi yoktur. Pencere açıkken de çalışır.

stdout'taki her satır tek bir JSON nesnesidir: ilerleme satırları `{"event":"progress",...}` ve en sonda tek bir sonuç, `{"ok":true,...}` ya da `{"ok":false,"error":{"code":"...","message":"..."}}`. Anahtarlar İngilizcedir. Çıkış kodları: `0` başarılı, `1` iş başarısız, `2` yanlış komut, seçenek ya da değer. `--result DOSYA` sonucu ayrıca bir JSON dosyasına yazar.

| Komut | Ne yapar |
| --- | --- |
| `devices` | Güvenilen cihazlar ve şu an ağda bulunan cihazlar; `online`, `ip` ve `can_send` alanlarıyla. `--wait SANİYE` arama süresidir (varsayılan 3; `0` aramadan yalnızca güvenilenleri listeler) |
| `send <dosya ya da klasör>... --to CİHAZ` | Dosya ve klasör gönderir; klasör kendi adıyla en üst klasör olur. `--timeout SANİYE` sürede bitmeyeni iptal eder |
| `send-text "<metin>" --to CİHAZ` | Kısa bir metin ya da bağlantı gönderir; `--stdin` metni stdin'den okur |
| `status` | Bu bilgisayarın cihaz adı, parmak izi, adresleri, portu, indirme klasörü ve pencereli uygulamanın açık olup olmadığı (yani alabilir mi) |
| `help [komut]` | Tüm komutlar, seçenekler ve örnekler (JSON) |
| `version` | Uygulama sürümü |

```powershell
PS> $r = .\TransferTCP.exe --cli send "D:\Raporlar" --to Laptop | Select-Object -Last 1 | ConvertFrom-Json
PS> $r.ok, $r.totals.ok, $r.device.ip
True
14
192.168.1.20
```

Yalnızca bu bilgisayarın zaten güvendiği cihazlara gönderilir: bir cihaz, pencerede iki yönden birinde bir kez aktarım yapılıp kabul edilince güvenilir olur. Komut satırı eşleştirme, kabul ve alma yapmaz; alma pencerede kalır. `--to` cihaz adını (pencerede verdiğiniz ad da olur), `devices` çıktısındaki `id` değerini ya da IP adresini alır; `IP:PORT` ağda aramadan doğrudan bağlanır (başka alt ağ ya da VPN için). Komut satırı yalnızca TLS ile gönderir; alıcıda şifreleme kapalıysa hiçbir şey gönderilmez ve sonuç `encryption_required` bildirir. Hiçbir şey gönderilmeden önce alıcı, güvenilen cihazın kimliğini ve o cihaz için hatırlanan TLS sertifikasını sunmalıdır; sunmazsa hiçbir şey gönderilmez ve sonuç `identity_mismatch` bildirir. Komut satırı hiçbir zaman sormaz ve hatırlanan sertifikayı değiştirmez. Sertifika, o cihaza pencereden bir kez gönderdiğinizde hatırlanır. Henüz hatırlanmadıysa hiçbir şey gönderilmez ve sonuç `identity_not_pinned` bildirir: cihaza pencereden bir kez gönderin ya da sunduğu sertifikaya şimdi güvenmek için `--pin` ekleyin (sonuç o zaman `identity_pinned_now: true` der). Hiçbir güvenilen cihazın son görülmediği bir adrese `IP:PORT` ile gönderirken yalnızca sertifikası hatırlanan cihazlar kabul edilir; `--pin` ile de sertifikası hatırlanmayan tek güvenilen cihaz. Pencerede bir cihaza verdiğiniz ad, pencerede olduğu gibi o cihazın adresine aittir; yalnızca o güvenilen cihaz orada yanıt verirse kullanılır. Komut satırı güvenilen cihazlar listesine cihaz eklemez. Alıcı bilgisayarda TransferTCP açık olmalıdır. `files` içindeki her girdi `ok`, `failed` (`error_code` ve `error` ile) ya da `cancelled` bildirir; gönderim sürerken `file_progress` satırları baytı, yüzdeyi, hızı ve kalan süreyi taşır. Kopan bağlantı, pencerede olduğu gibi yaklaşık bir dakika yeniden denenir. stdout'taki ASCII dışı karakterler `\uXXXX` kaçışıyla yazılır; Windows PowerShell 5.1 de doğru okur. `cmd.exe`'de kabuğun sonucu beklemesi için `start /wait` kullanın ya da çıktıyı bir boruya verin. Gönderimi durdurmak için süreci sonlandırın ya da terminalde `Ctrl+C`'ye basın: bitmemiş dosyalar iptal edilir, alıcıya bildirilir ve sonuç `cancelled` bildirir. Alıcı bilgisayar iptal ederse sonuç `cancelled_by_receiver` bildirir (çıkış kodu `1`).

## Kaynaktan derleme

Gerekenler: Windows 10 ya da 11, [Rust](https://rustup.rs) (sürümü `rust-toolchain.toml` belirler, rustup kendisi kurar; Windows'ta
her Rust programı gibi Visual Studio C++ derleme araçlarını ister), [Node.js](https://nodejs.org) 22 ya da yenisi ve
[CMake](https://cmake.org) (şifreleme kütüphanesi için).

```powershell
git clone https://github.com/Aseloth99/transfertcp.git
cd transfertcp
npm ci
npm run build
cargo build --release -p transfertcp --features custom-protocol
```

Program `target\release\transfertcp.exe` olur. Geliştirirken `npm run tauri dev` arayüzü canlı yenilemeyle açar; tek başına `npm run dev`
arayüzü örnek verilerle tarayıcıda gösterir. Geliştirme derlemesi ayarlarını ve verisini kendi klasöründe tutar, kendini güncellemez.

Testler:

```powershell
cargo test --workspace
cargo clippy --workspace --all-targets
npm run check
npm test
```

`cargo test` bu bilgisayarda (127.0.0.1) ve geçici klasörlerde kalır; ayarlarınıza, panonuza ve kayıt defterine dokunmaz.

## Mimari

```
transfertcp/
├── crates/
│   ├── tt-core/       saf mantık, ağ yok: protokol mesajları, ayarlar, güven kayıtları, gelen gönderimlerin kabulü,
│   │                  dosya adları, aktarım durumları
│   ├── tt-win/        Windows katmanı: ağ arabirimleri, dosyalar ve boş alan, cihazın kimliği
│   ├── tt-net/        motor: cihaz bulma, TLS, kaldığı yerden süren gönderme ve alma, klasör eşitleme, telefonun
│   │                  sayfası (web/), SQLite deposu
│   └── link-kit/      başka ağdaki bilgisayara giden yol: buluşma noktası, geçit açma, QUIC tüneli
├── src-tauri/         uygulama: pencereler, tepsi, bildirimler, güncelleyici, Dosya Gezgini menüsü, katılımsız kurulum,
│                      açılışta başlatma, --cli
├── src/               Svelte 5 arayüzü: ana pencere, iletişim kutuları, ayarlar, tepsi menüsü; app.css (Neumorfik) ve
│                      glass.css (Cam)
├── tests/             arayüz mantığının testleri (node --test)
└── docs/              README görselleri
```

Aktarımlar bağlantı başına bir iş parçacığı ve engellemeyen soketler kullanır; yalnızca başka ağlara giden tünel tokio üzerinde
çalışır, o da ancak bir cihaz eşleşince. Okuma, şifreleme ve yazma üst üste biner; hızlı bir ağda sınır program değil ağdır.

## Lisans

[MIT](LICENSE) © 2026 Mustafa Açık
