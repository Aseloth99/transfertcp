<div align="center">

# TransferTCP

**Aynı ağdaki bilgisayarlar arasında dosya ve klasör gönderin. Hesap yok, bulut yok.**

[English](README.md) | [Türkçe](README.tr.md)

![Lisans: MIT](https://img.shields.io/badge/lisans-MIT-blue.svg)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6.svg)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)
![Arayüz: PyQt6](https://img.shields.io/badge/aray%C3%BCz-PyQt6-41CD52.svg)
![Aktarım: TLS 1.3](https://img.shields.io/badge/aktar%C4%B1m-TLS%201.3-informational.svg)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light.webp">
  <img alt="TransferTCP ana penceresi: solda yakındaki cihazlar, sağda bırakma alanı ve süren aktarımlar" src="docs/images/transfertcp-light.webp" width="860">
</picture>

<sub>Ekran görüntüleri örnek verilerle hazırlanmıştır.</sub>

</div>

## Öne Çıkanlar

- **Cihazları kendiliğinden bulur.** Aynı ağda TransferTCP çalıştıran bilgisayarlar cihaz listesinde görünür; istediğiniz cihazı IP adresiyle de ekleyebilirsiniz.
- **Şifreli ve karar sizde.** Aktarımlar TLS 1.3 üzerinden yapılır ve iki bilgisayar da kimliğini kanıtlar. Diske bir şey yazılmadan önce kimin hangi dosya ve klasörleri, ne boyutta gönderdiğini görürsünüz; güvendiğiniz cihazlar cihaz başına sormadan kabul edilebilir.
- **Sağlam.** Kopan aktarım yeniden denenir ve yarım dosyadan devam eder. Alınan dosya SHA-256 ile doğrulanır; yarım kalan dosya asıl dosyanın yerine geçmez.
- **Denetim sizde.** Aktarımı duraklatın, sürdürün, iptal edin; hız sınırı, aynı anda aktarım sayısı ve parça boyutu ayardır; bekleyenler "Sırada" olarak ayrı görünür.
- **Klasörler dahil.** Dosyaları ya da klasörleri pencereye sürükleyin; klasör iç yapısıyla birlikte gider.
- **Yazı ve bağlantı da.** **Metin Gönder** güvenilen bir cihaza kısa bir not ya da bağlantı gönderir; orada bir pencerede açılır, **Kopyala** ile tek tıkla panoya alınır.
- **Yolunuza çıkmaz.** Pencereyi kapatmak uygulamayı sistem tepsisine gizler; isterseniz oturum açılışında kendiliğinden başlar.
- **Görünüm sizin seçiminiz.** Açık, koyu ya da sistem teması, on vurgu rengi, Türkçe ve İngilizce.

## Özellikler

### Aktarım

| Özellik | Ayrıntı |
|---|---|
| Cihaz bulma | Yerel ağda UDP yayını; yanıt vermeyen cihazlar çevrimdışı işaretlenir. Favori (yıldız) ve IP adresi ile port girerek elle ekleme. |
| Gönderme | Sürükle-bırak ya da **Dosya Seç** / **Klasör Seç**. Önce bir hedef seçilmelidir; çevrimiçi bir cihaz seçili değilken gönderme denetimleri pasiftir. Birden çok cihaz seçerek (Ctrl+tık, Shift+tık, Ctrl+A) aynı dosya, klasör ya da metni hepsine birden gönderebilirsiniz. |
| Alma | Her gönderim tek soru olarak gelir: gönderenin adı ve adresi, üst düzey dosya ve klasörler boyutlarıyla, toplam; kabul yalnızca bu dosyaları, bu adlarla içeri alır. Varsayılan düğme **Reddet**'tir ve hiçbir şey yazdırmaz; yanıtlanmayan soru 2 dakika sonra reddedilir. **Güvenilen Cihazlar** (Ayarlar > Güvenlik > **Yönet**) her cihaz için **Sormadan Kabul Et** ayarını (cihaz kimliğini kanıtladıktan sonra) tutar ve cihazı kaldırır. Dosyalar seçtiğiniz indirme klasörüne gider. Aynı adlı dosyanın üzerine yalnızca **Aynı Adlı Dosyanın Üzerine Yaz** açıksa (varsayılan açık) atomik olarak yazılır; kapalıysa ya da hedef kilitliyse yeni dosya `ad (1).uzanti` adıyla kaydedilir. |
| Metin | **Metin Gönder** (bırakma alanındaki düğme, **Ctrl+T** ile **Dosya > Metin Gönder…** ya da cihazın sağ tık menüsü) en çok 100.000 karakter gönderir; bırakma alanına sürüklenen yazı ya da web bağlantısı pencereyi dolu açar. Alıcı metni **Kopyala** (metin tek bir web adresiyse **Bağlantıyı Aç** da) düğmeli bir pencerede görür; bildirimde metin değil yalnızca gönderen yazar. İki taraf da geçmişte tutar. İki bilgisayarda da 1.0.9 ya da üstü gerekir. |
| Güvenilirlik | Bağlantı kopunca otomatik yeniden deneme, yarım `.part` dosyasından devam, biten dosyanın SHA-256 ile doğrulanması. Doğrulanan aktarımın kartında **SHA-256 doğrulandı** yazar; sağ tık menüsündeki **SHA-256'yı Kopyala** özeti kopyalar. |
| Denetim | Aktarımı duraklatma, sürdürme, iptal etme; **Gönderimleri İptal Et** süren her şeyi iptal eder (düğme üçten fazla aktarım sürerken görünür). Hız sınırı MB/s (0 = sınırsız), aynı anda 1 ile 10 aktarım, 512 KB ile 4 MB parça boyutu. |
| Geçmiş | Biten aktarımlar ve metinler yerel bir SQLite veritabanında saklanır; **Ctrl+H** ile görülür, aranır (metinlerin içinde de), istenince temizlenir. |

### Uygulama

| Özellik | Ayrıntı |
|---|---|
| Tepsi | Pencereyi kapatmak (X) onu tepsiye gizler. Çıkmak için **Ctrl+Q**, **Dosya > Çıkış** ya da tepsi menüsündeki **Çıkış** kullanılır. Tepsi menüsünde Göster/Gizle, Ayarlar, Tema, Dil ve Çıkış vardır. |
| Bildirimler | Bir dosya ya da klasör aktarımı bittiğinde veya başarısız olduğunda ve güven isteklerinde, pencere ön planda değilken masaüstü bildirimi verilir. Kapatılabilir. |
| Açılışta başlatma | **Açılışta Başlat** ayarı, varsayılan kapalı. İsteğe bağlı olarak tepside küçültülmüş başlar. |
| Görünüm | Tema, dil ve vurgu rengi başlık çubuğundan ya da Ayarlar'dan değiştirilir; Ayarlar'da seçim pencerede anında denenir, İptal edilirse eski görünüme dönülür. |
| İlk açılış | Tek bir karşılama penceresi cihaz adını ve indirme klasörünü sorar. Pencereyi kapatırsanız bilgisayar adı ve İndirilenler klasörüyle devam edilir. |
| Tek kopya | İkinci kez başlatmak, çalışan pencereyi öne getirir. |
| Dosya Gezgini | **Sağ Tık Menüsüne Ekle** (Ayarlar > Genel, varsayılan kapalı, yalnızca geçerli kullanıcı) dosya ve klasörlerin sağ tık menüsüne **TransferTCP ile Gönder**, **Gönder** menüsüne (birden çok öğe için) TransferTCP ekler. Bir ya da birden çok çevrimiçi cihazı seçeceğiniz pencere açılır. |
| Güncelleme | Günde bir güncelleme denetimi, isteğe bağlı otomatik kurulum, sunucu duyuruları. [Güncelleme ve duyurular](#güncelleme-ve-duyurular) bölümüne bakın. |

## Kurulum

### Resmî ikili

Tek dosyalık Windows sürümü **https://macik.com.tr** adresinde bulunur. Kurulum gerektirmez; iki bilgisayarda da çalıştırın. Windows Güvenlik Duvarı ilk açılışta izin isterse **özel ağlar** için izin verin.

Her [GitHub sürümünde](https://github.com/Aseloth99/transfertcp/releases/latest) o sürümün etiketindeki kaynaktan derlenmiş bir exe de bulunur. Güncellemelerini resmî sürümle aynı kanaldan alır.

**Katılımsız kurulum:** aynı exe `TransferTCP-Katılımsız.exe` adıyla kaydedilip (adında "Katılımsız" ya da "Katilimsiz" geçmesi yeter) açılınca programı bu kullanıcıya kurar; soru sormaz, yönetici izni istemez: `%LOCALAPPDATA%\Programs\TransferTCP` klasörüne kopyalanır, Başlat menüsü ve masaüstü kısayolu ile Ayarlar > Uygulamalar'da bir kaydı olur, oradan kaldırılabilir (ya da `TransferTCP.exe --kaldir`; sessiz kaldırma için `--sessiz` eklenir). Başka bir adla exe taşınabilir olarak çalışır.

### Kaynaktan

Python 3.12 ve bir masaüstü oturumu gerekir.

```bash
git clone https://github.com/Aseloth99/transfertcp.git
cd transfertcp
python -m pip install -r requirements.txt
python main.py
```

`python main.py --minimized` uygulamayı tepside gizli başlatır. Betikler için [Komut satırı](#komut-satırı-betikler-ve-yapay-zekâ-için) bölümüne bakın.

## Kullanım

1. TransferTCP'yi iki bilgisayarda da (aynı yerel ağda) başlatın.
2. Soldaki **Cihazlar** listesinden öbür bilgisayarı seçin. Listede yoksa (örneğin farklı bir alt ağdaysa) **+** ile IP adresiyle ekleyin, yeniden taramak için **Yenile**'yi kullanın.
3. Dosyaları ya da klasörleri bırakma alanına sürükleyin veya **Dosya Seç** / **Klasör Seç** düğmelerini kullanın.
4. Alıcı bilgisayarda ilk seferde güven isteğini onaylayın (pencere göndericinin parmak izini gösterir). Güvenilen bir cihazdan sonraki aktarımlar onay istemez.
5. İlerlemeyi aktarım listesinden izleyin. Bir öğedeki duraklat ve iptal düğmelerini, biten kayıtları kaldırmak için **Listeyi Temizle**'yi, süren her şeyi durdurmak için **Gönderimleri İptal Et**'i kullanın.

İlk açılıştan sonra uygulama varsayılan olarak tepside gizli başlar (**Başlangıçta Sistem Tepsisine Küçült**). Pencereyi getirmek için tepsi simgesine tıklayın ya da programı ikinci kez başlatın.

### Klavye kısayolları

| Kısayol | İşlem |
|---|---|
| `Ctrl+O` | Dosya Gönder (Dosya menüsü) |
| `Ctrl+T` | Metin Gönder (Dosya menüsü) |
| `Ctrl+H` | Transfer Geçmişi |
| `Ctrl+,` | Ayarlar |
| `F1` | Hakkında |
| `Ctrl+Q` | Uygulamadan çık (pencerenin X'i yalnızca gizler) |

### Ayarlar

| Sekme | Seçenekler |
|---|---|
| Genel | Cihaz adı; tema ve dil; **Açılışta Başlat**, **Başlangıçta Sistem Tepsisine Küçült** (varsayılan açık); masaüstü bildirimleri. |
| Transfer | İndirme klasörü; transfer portu (1024 ile 65535, varsayılan 38520); parça boyutu; hız sınırı; eşzamanlı transfer; **Transfer Bitince Dosyayı Otomatik Aç**; **Aynı Adlı Dosyanın Üzerine Yaz**. |
| Ağ ve Gelişmiş | Günlük tutma ve günlük seviyesi; transfer geçmişi; **Güncellemeleri Otomatik Kontrol Et**, **Güncellemeleri Otomatik Kur**; **Uçtan Uca Şifreleme (TLS 1.3)**; **Herkesten Soru Sormadan Dosya Kabul Et** (varsayılan kapalı); **Güvenilen Cihazları Temizle**. |

Yapılandırma dosyası, kullanıcıya özel uygulama klasöründeki `config.json` dosyasıdır (Windows'ta `%APPDATA%\TransferTCP`). Programın yanındaki bir `config.json`, yalnızca kullanıcı yapılandırması henüz yokken bir kez tohum olarak okunur.

## Ağ ve güvenlik

| Öğe | Değer |
|---|---|
| Aktarım | TCP, varsayılan port 38520 (Ayarlar'dan değiştirilebilir). |
| Cihaz bulma | UDP yayını, port 38521; meşgulse sırayla 38522 ve 38523'e geçilir. |
| Şifreleme | Yetenekleri anlaşan bir JSON el sıkışmasından sonra, iki taraf da izin veriyorsa bağlantı TLS 1.3'e yükseltilir. |
| Güven | Her cihaz bir parmak izi sunar: yerel donanım ve işletim sistemi tanımlayıcılarının SHA-256 özeti. Cihaz bulma sırasında ağda duyurulur ve gelen gönderim penceresinde gösterilir. Şifreli bağlantıda gönderen de kimliğini kendi TLS sertifikasıyla kanıtlar (karşılıklı TLS); alıcı cihazı kabul ettiğinizde bu sertifikayı sabitler, bu yüzden kopyalanan bir parmak izi size dosya göndermeye yetmez. İlk temas ve daha önceki bir sürümle güvenilmiş bir cihazın kimliğini ilk kez kanıtladığı gönderim onayınızı ister; kimliği ya da sertifikası değişen veya sabit kimliğini kanıtlayamayan cihaz her zaman uyarıyla sorulur. Gönderirken TransferTCP, güvenilen cihazın TLS sertifikasını, o cihaz için bildiği adrese yapılan ilk şifreli aktarımda hatırlar; bu, o cihazdan gelen dosyalar için **Sormadan Kabul Et**'i açmaz. Sonra farklı bir sertifika görürse göndermeden önce sorar (o bilgisayarda yeniden kurulum ya da başka bir Windows hesabı da sertifikayı değiştirir) ve o cihaza hiçbir zaman şifresiz göndermez. |

TLS, ilk çalıştırmada üretilen kendinden imzalı bir sertifika kullanır ve bir sertifika otoritesi yoktur; koruma, parmak izini ilk seferde sizin onaylamanıza dayanır. Güvendiğiniz ağlar için bir araç olarak düşünün. Ayarlar'dan şifrelemeyi kapatırsanız veri düz TCP ile gider.

## Güncelleme ve duyurular

- **Güncellemeleri Otomatik Kontrol Et** açıksa günde bir kez uygulama `macik.com.tr`'ye yeni sürüm olup olmadığını sorar. Varsa başlık çubuğunda ve tepsi menüsünde **Güncelle · vX** düğmesi çıkar.
- İndirmeler yalnızca `macik.com.tr` üzerinden HTTPS ile kabul edilir ve sunucunun verdiği SHA-256 sağlama toplamıyla denetlenir. Ardından çalışan exe değiştirilir ve uygulama yeniden başlar. Yeni sürüm arka arkaya iki kez açılışta başarısız olursa önceki exe geri gelir ve o sürüm bir daha önerilmez.
- **Güncellemeleri Otomatik Kur** açıkken güncelleme, uygulama boştayken (süren aktarım yok, açık pencere ya da diyalog yok, ana pencere gizli ya da simge durumunda) sessizce kurulur ve yalnızca sunucu bir sağlama toplamı verdiyse. Aksi halde güncelleme düğmesi sürüm notlarıyla bir pencere açar.
- Uygulama içi kurulum, paketlenmiş Windows çalıştırılabilir dosyası için çalışır. Kaynaktan çalışan kopya yalnızca güncelleme olduğunu bildirir.
- Sunucu ayrıca tek satırlık bir duyuru yayımlayabilir. Pencerenin üstünde görünür ve kapatma düğmesiyle kapatılır.

## Komut satırı (betikler ve yapay zekâ için)

`TransferTCP.exe --cli <komut> [seçenekler]` bu bilgisayarın zaten güvendiği cihazlara dosya, klasör ve metin gönderir ve cihazları listeler; pencere açılmaz, tepsi simgesi, bildirim ve güncelleme denetimi yoktur. Pencere açıkken de çalışır. Kaynaktan: `python main.py --cli <komut>`.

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

## Mimari

```mermaid
flowchart LR
    subgraph GUI["src/gui"]
        MW["Ana pencere"]
        DL["Cihaz listesi"]
        TI["Aktarım öğeleri"]
        TR["Tepsi, bildirimler, diyaloglar"]
    end
    APP["src/app.py<br/>Uygulama denetleyicisi"]
    subgraph CORE["src/core"]
        DISC["discovery.py<br/>UDP yayını"]
        SRV["server.py<br/>alma"]
        CLI["client.py<br/>gönderme, yeniden deneme"]
        TM["transfer.py<br/>kuyruk ve işçiler"]
        CR["crypto.py<br/>TLS kimliği, güven"]
        PR["protocol.py<br/>iletiler, yetenekler"]
    end
    DB[("SQLite<br/>geçmiş, cihazlar")]
    GUI <--> APP
    APP --> DISC
    APP --> SRV
    APP --> CLI
    APP --> TM
    SRV --> CR
    CLI --> CR
    SRV --> PR
    CLI --> PR
    APP --> DB
```

```text
main.py                  giriş noktası: tek kopya kilidi, DPI, çökme günlüğü, başlatma/durdurma bağlantıları
src/
  cli.py                 komut satırı (--cli): devices, send, send-text, status
  app.py                 Uygulama denetleyicisi: çekirdek bileşenleri ve arayüzü bağlar
  core/
    discovery.py         UDP varlık yayınları, cihaz tablosu, elle eklenen cihazlar
    server.py            TCP dinleyici: el sıkışma, güven onayı, alma, devam, bütünlük
    client.py            Gönderici: el sıkışma, TLS yükseltme, parçalar, yeniden deneme
    transfer.py          Aktarım kuyruğu ve işçi iş parçacıkları
    protocol.py          Uzunluk önekli JSON iletileri, yetenek anlaşması
    crypto.py            Cihaz sertifikası, TLS 1.3 bağlamları, parmak izi, güven deposu
    netio.py             Soket yardımcıları (keepalive, dinleme soketleri, tam okuma)
  models/                Cihaz ve Transfer modelleri, SQLite veritabanı
  gui/                   Ana pencere, cihaz listesi, aktarım öğeleri, ayarlar, diyaloglar, tepsi, bildirimler
  utils/
    config.py, paths.py  Ayarlar ve kullanıcıya özel klasörler (Windows, macOS, Linux)
    locales.py           Türkçe ve İngilizce metinler
    updater.py           Güncelleme denetimi
    update_installer.py  İndirme, SHA-256 denetimi, kurulum
    self_update.py       Geri alma destekli, süreç içi exe değiştirme
    update_policy.py     Güncelleme için adres ve sağlama toplamı kuralları
    remote_notice.py     Sunucu duyurusunun ayrıştırılması
    startup.py           Açılışta başlatma (Windows Run anahtarı; macOS ve Linux autostart_unix.py ile)
    notify.py            Masaüstü bildirimleri
    cli_io.py            --cli altyapısı: JSON Lines çıktısı, argüman ayrıştırma, konsola bağlanma
tests/                   unittest paketi (yalıtılmış kullanıcı klasörleri, loopback soketleri, gerçek kayıt defterine yazma yok)
assets/                  Simgeler ve QSS temaları (koyu, açık)
```

## Derleme

```bash
python -m pip install -r requirements-build.txt
python -m PyInstaller TransferTCP.spec --noconfirm --clean
```

Tek dosyalık çalıştırılabilir dosya `dist/TransferTCP.exe` olarak yazılır. Spec dosyası `assets/` klasörünü ve simgeyi gömer; Windows sürüm kaynağını `file_version_info.txt` sağlar (sürümü `src/utils/updater.py` içindeki `UpdateChecker.CURRENT_VERSION` ile aynı olmalıdır; bir test bunu denetler).

## Testler

```bash
python -X utf8 -m unittest discover -s tests
```

Testler Qt'nin offscreen platformunu kullanır, kullanıcının uygulama klasörlerini geçici bir dizine yönlendirir, yalnızca loopback soketlerine bağlanır ve gerçek Windows kayıt defterine yazmayı engeller. Yalnızca POSIX'te geçerli davranışları sınayan bazı testler Windows'ta atlanır.

## Platform desteği

Windows birincil platformdur ve proje yalnızca orada çalıştırılmıştır. macOS ve Linux kod yolları (yapılandırma klasörleri, açılışta başlatma, bildirimler) sahte nesnelerle birim testlerinden geçer ama o sistemlerde hiç çalıştırılmamıştır; deneysel sayın. Uygulama içi kendini güncelleme yalnızca Windows'ta vardır.

## Lisans

Kaynak kod [MIT Lisansı](LICENSE) ile yayımlanmıştır.

TransferTCP, GPL-3.0 ya da ticari lisansla sunulan PyQt6'yı kullanır. Buradaki kaynak kod MIT'tir; ikili dosya dağıtırsanız bunlara PyQt6'nın lisans koşulları uygulanır. TLS ve sertifika işlemleri [cryptography](https://cryptography.io) paketini kullanır.
