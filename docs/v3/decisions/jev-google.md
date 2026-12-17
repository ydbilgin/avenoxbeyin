# Karar notu: Gemini Decisions API, Jev için açık seçimli sağlayıcı

Durum: önerildi; tasarım issue'su açılınca PR açıklamasında bağlanır. Kullanıcı belgesi: [JEV.md, Google bölümü](../JEV.md#google-gemini-decisions-api-isteğe-bağlı). Bu not yalnız Jev'in karar (yeniden sıralama ve susma) adımını kapsar. Embedding ile aday bulma ayrı bir konudur ve #1195 / #1177 çizgisinde ele alınır.

## Sorun

Jev bugün TypeSafe API anahtarıyla ya da OpenRouter hesabıyla çalışıyor. Gemini API'yi zaten kullanan birinin elinde bir Gemini API anahtarı var; Gemini API'de de aynı türden tipli karar soruları soran bir Decisions uç noktası var (`gemini-decision-1`, 2026-12-15'ten beri `gemini-decision-2`). Bu kullanıcı Jev'i ek bir hesap açmadan kullanamıyor.

## Değerlendirilen seçenekler

1. **`base_url`'i Google'a çevirmek.** Reddedildi: yol, anahtar başlığı (`x-goog-api-key`) ve gövde (`state` yerine `input`) farklı; `TYPESAFE_API_KEY` Google'a gidebilirdi.
2. **Yalnız gölge sağlayıcı.** İlk taslak buydu (2026-12-11). Ölçümden sonra gereksiz bulundu: OpenRouter'daki gibi ölçülen modele ayrı eşik satırı vermek ve ölçülmeyen modeli gölgede tutmak aynı güvenceyi veriyor, kullanıcıya da bir yarar sağlıyor.
3. **Yeni `google` sağlayıcısı, model başına ölçülmüş eşik satırı, ölçülmeyen model gölgede.** Seçildi. OpenRouter kararının (#1194) üç koşulu korunur: varsayılan davranış değişmez, anahtarın ortamda bulunması onay değildir, kalibrasyon yalnız ölçülen modele uygulanır.

## Karar

- `PROVIDERS` listesine `google` eklendi. Seçim yalnız `set_mode(provider='google')` (`jev ... --provider google`) ile olur. `GEMINI_API_KEY` yalnız kayıtlı sağlayıcı `google` iken okunur (ortamdan ya da mevcut `env_file`'dan).
- Adres sabit `https://generativelanguage.googleapis.com/v1beta/decisions`; anahtar `x-goog-api-key` başlığında. `base_url` / `TYPESAFE_BASE_URL` kullanılmaz; yönlendirme reddedilir (`_NoRedirect`).
- Ayar `jev.json` içinde `google: {model}` bloğunda; `gemini-decision-N[-sürüm]` dışında model reddedilir. Blok her zaman yazılır, böylece önceki sürümler dosyayı geçersiz sayar (danışman kapalı). Bloksuz `provider: google` geçersizdir: önceki sürümler bilinmeyen sağlayıcıyı `typesafe` gibi okuduğundan elle yazılmış böyle bir dosya geri almada notları TypeSafe'e gönderebilirdi. Varsayılan model `gemini-decision-2`; `--model` ile seçilir.
- Gövde çevirisi `google_wire()`: `{model, input: json.dumps(state), questions}`. Cevaplar mevcut doğrulayıcılardan (`_nouls`, `_scores`, `_choices`) değişmeden geçer; canlı cevaptaki fazladan `legend` ve `confidence` alanları zararsız. Kullanım sayacı `total_input_tokens` / `total_output_tokens`'tan okunur. `max_input_chars` gönderilen gövdeye uygulanır (`request_chars`): `input` JSON içinde JSON metni olduğu için iki kez kaçışlanır; bütçe denetimi ve `context --jev` paketlemesi bu uzunluğu kullanır.
- Eşikler: `THRESHOLDS` içinde `('google', 'gemini-decision-1')` 0,20 / 0,40 / 0,60 / 0,80 ve `('google', 'gemini-decision-2')` 0,30 / 0,40 / 0,70 / 0,80 (kapı / tutma / kurtarma / güven), ikisi de `verified: true`.
- Cevapta model adı yok. Bu yüzden OpenRouter'dan farklı olarak satırı **ayardaki model** seçer (`_google_calibration`). Başka her ad `on` modunda bile gölge gibi işlenir: `mode: "shadow"`, `calibration: "unverified_for_model"`, `model_unverified`. Kural `auto_context`, `context --jev`, `jev-answer` ve `jev-memory` yollarının hepsinde geçerlidir; önbellekten okunan cevaba da uygulanır. Önbellek anahtarı istek gövdesini, dolayısıyla modeli içerir; model değişince eski cevap kullanılmaz. Cevapta `model` alanı gelirse ayardaki adla aynı olmalıdır, değilse cevap atılır (`model_mismatch`). Çağrı kaydı `configured_model` alanını taşır.
- Önbellek anahtarına sağlayıcı ve adres zaten giriyor; ayrıca `wire: google_input_json` eklendi. Önbellekte yalnız doğrulanmış puanlar durur; anahtar, istem ve not metni yazılmaz.

## Main ile denklik

`google` seçilmemiş her ayarda davranış `main` ile aynıdır: değişen yerler yalnız `provider == 'google'` dallarında ve `context --jev`'in kalibrasyon işaretinde (`openrouter` dalına `google` eklendi). `GEMINI_API_KEY` ortamda bulunsa da `typesafe`, `openrouter`, `vercel` ve sağlayıcısız ayarlar onu okumaz (test: `ExplicitChoiceTest`).

Görünen değişiklikler: `jev --provider` yeni bir seçenek alır, `--model` Gemini Decisions adlarını da kabul eder, `--help` metni değişti; `jev status` Google seçiliyken `google` (`model`, `endpoint`, `measured_models`), `key_variable`, `calibration` ve `auto_context_applied` döndürür.

## Ölçüm

Ayrıntı ve tablo: [JEV.md, Google ölçümü](../JEV.md#google-ölçümü). Özet: herkese açık sentetik küme [Pirkn/beyin-retrieval-eval](https://github.com/Pirkn/beyin-retrieval-eval) (`paraphrase_v2_*`, `controls_v2_*`), depodaki `decision_quality.json` ve 12 sentetik `memory_assessment` vakası; istekleri motorun kendi istemcisi kurdu. Eşikler dev'de seçildi, holdout'a değiştirilmeden uygulandı. İki modelde de holdout'ta 58/58 hedef tutuldu ve kurtarıldı, kontrollerde not teslimi 0, kurtarma eşiğinin üstünde konu dışı not 0/654; 45 `answer_check` + `memory_assessment` kararında güven ≥ 0,8 iken yanlış ama emin karar 0. v1 2026-12-11'de ölçüldü, 2026-12-16'da aynı isteklerle aynı sayıları verdi.

## Riskler

- **API'nin belgesi ve sürümü.** Decisions bir `v1beta` uç noktası. Biçim değişirse doğrulama hatası olur ve yerel sonuç kullanılır.
- **Model adı cevapta yok.** Google aynı adın arkasındaki modeli değiştirirse cevaptan anlaşılmaz. Belge ve `jev status` önce gölge modla bakmayı önerir.
- **Hız sınırı.** v2 ölçümünün bir koşusunda 285 isteğin 31'i 429 döndü (o koşu atıldı, yeniden koşuda 0). 429 yerel sonuca düşer.
- **Ücret ve kota.** Çağrılar kullanıcının Gemini API hesabına yazılır. `jev status --check` Google'ı yoklamaz; `doctor` ağa çıkmaz.
- **Veri yolu.** İstem ve aday kesitleri Google'a gider; seçim açık, kapsam Jev ile aynı.

## Kapsam dışı

Embedding aday kaynağı (#1195); Vertex AI uç noktası; `box` soru tipi; Google için `jev status --check` yoklaması; işletim sistemi anahtar deposundan anahtar okuma; `context --jev` kesiminin (`score >= 1,0`) satıra taşınması; eşik kalibrasyon betiği.

## Geri alma

- Bu sürümde: `python beyin.py jev on --provider typesafe` ya da `jev off`. Blok saklanır, zararsızdır. v1'e dönmek için `jev on --provider google --model gemini-decision-1`.
- Önceki sürüme `rollback`: `google` bloğu önceki sürümlerde `config_invalid` sayılır, danışman kapanır, ağ çağrısı olmaz. Eski sürümde Jev'i açmak için önce bu sürümde `jev off --provider typesafe` (ya da `jev on --provider typesafe`; yalnız `jev off` sağlayıcı adını bırakır), sonra tanınmayan blokların hepsi silinir; yalnız blok silinip `provider: google` bırakılırsa önceki sürüm TypeSafe'e gönderir (JEV.md, Google geri alma).

## Doğrulama

- Çevrimdışı: `tests/v3_jev_google_test.py` (açık seçim ve anahtar matrisi, `--model` doğrulaması, iki ölçülmüş satırın değerleri, ölçülen modelde `on` uygulanması, ölçülmeyen modelin dört yolda, paketlenmiş havuzda ve önbellekten gölge okunması (ölçülen modelde aynı cevapların uygulandığı karşı örnekle), v1 ve v2 eşiklerinin aynı cevaplarda farklı karar vermesi, politika sabitken yalnız modelin önbelleği ayırması, Google gövdesine uygulanan bütçe ve paketleme, bloksuz `provider: google` reddi, cevaptaki yabancı `model` alanı, kayıtta `configured_model`, gizlilik kapıları (`private`, `remote_allowed: false`, `sensitivity: sensitive`, `.beyin-remote.json`, sır taraması, geçersiz politika), her amaç için gövde çevirisi, cevap eşlemesi, bozuk cevaplar, eksik anahtar, `env_file`, önbellek ve kayıtta anahtar ya da metin olmaması, gerçek taşıyıcının başlığı, yerel sunucuyla gerçek bir 302 yönlendirmesinin reddi ve anahtarın hedefe ulaşmaması, sabit adres, geri alma bloğu, gerçek store üzerinde `auto_context`, CLI ve insan çıktısı).
- Canlı (sentetik metin): 2026-12-11'de ilk dalın istemcisiyle `auto_context`, `retrieval` ve `answer_check`; 2026-12-16'da aynı sağlayıcı koduyla iki modelin ölçüm koşuları (tablodaki koşularda bozulma yok; atılan bir koşuda 429), anahtar kayıtta ve önbellekte yok. Bu dalın son hâli canlı API'ye karşı ayrıca koşulmadı; çevrimdışı testler aynı istek ve cevap biçimini kullanır.
