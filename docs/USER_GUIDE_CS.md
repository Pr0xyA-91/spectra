# SPECTRA — Jednoduchá uživatelská příručka (Čeština)

> **Platí pro:** SPECTRA Build `20261231.0942` (Windows & Linux)
> **Pro koho je tento návod:** Pro servisní techniky i běžné uživatele kávovarů, kteří nechtějí řešit složité programátorské detaily. Návod vás krok za krokem provede základním používáním programu, zapnutím místní AI a opravou špatných počitadel nápojů.
> **Podporované kávovary:** **224 katalogizovaných modelů (182 Jura + 42 Nivona)** a navíc podpora ovladačů **Kalerm / Lamanti-KL** a **Jetinno / Lamanti-JN** (přes kabel i bezdrátové BLE).

<p align="center">
  <img src="images/spectra_overview_workflow.svg" alt="Přehled pracovního okna SPECTRA" width="100%">
</p>

---

## Obsah příručky

1. [Spuštění programu a přepnutí do češtiny](#1-spuštění-programu-a-přepnutí-do-češtiny)
2. [Připojení kávovaru (a bezpečnost)](#2-připojení-kávovaru-a-bezpečnost)
3. [Základní používání programu](#3-základní-používání-programu)
4. [Připojení a zapnutí lokální AI](#4-připojení-a-zapnutí-lokální-ai)
5. [Oprava špatných počitadel pomocí AI (Kalibrace offsetů)](#5-oprava-špatných-počitadel-pomocí-ai-kalibrace-offsetů)
6. [Sdílení opravy přes GitHub (nepovinné)](#6-sdílení-opravy-přes-github-nepovinné)
7. [Časté potíže a rychlá pomoc](#7-časté-potíže-a-rychlá-pomoc)

---

## 1. Spuštění programu a přepnutí do češtiny

### Na Windows
1. Pro první instalaci spusťte **`spectra_setup.exe`** (program se nainstaluje do vašeho uživatelského účtu, bez potřeby složitého nastavování).
2. Při aktualizaci na novější verzi stačí spustit **`spectra_update.exe`**.
3. Program pak kdykoli zapnete ikonou **SPECTRA** (nebo souborem **`spectra.exe`**). Otevře se přímo hlavní okno programu na celou obrazovku.

### Na Linuxu
1. Otevřete terminál ve složce s programem a spusťte:
   ```bash
   ./run_ui.sh
   ```
   *(Pokud používáte kabel poprvé a program port nevidí, přidejte se do skupiny pro sériové porty příkazem `sudo usermod -aG uucp "$USER"` na Arch/Omarchy nebo `sudo usermod -aG dialout "$USER"` na Ubuntu/Debianu a poté se odhlaste a znovu přihlaste.)*

### Jak přepnout program do češtiny a spustit průvodce
Ve výchozím nastavení je program v angličtině. Při prvním spuštění se automaticky otevře **Interaktivní průvodce**, kde si jazyk vyberete hned na první obrazovce.
Kdykoli později můžete jazyk přepnout nebo průvodce znovu spustit takto:
1. Klikněte v horní liště na tlačítko **`CONFIG`** / **`NASTAVENÍ`** (ikona ozubeného kolečka ⚙️).
2. Hned nahoře pod nadpisem okna uvidíte přepínač **`Language / Jazyk`** — klikněte na **`Čeština (CS)`**. Celý program se okamžitě přepne do češtiny.
3. V dolní části okna nastavení najdete také tlačítko **`🎓 Spustit interaktivního průvodce`** (a volbu, zda se má zobrazovat při startu).

### Další režimy spuštění a příkazová řádka (CLI)
- **Čistý Rust režim (`--pure-rust`):** `spectra-shell.exe --pure-rust` (Windows) nebo `cargo run -p spectra-shell -- --pure-rust` (Linux) spustí ultra-rychlou nativní aplikaci bez Python sidecaru.
- **Příkazová řádka (`--cli`):**
  ```bash
  ./run.sh --cli --list-ports
  ./run.sh --cli --list-models
  ./run.sh --cli --demo --demo-model S8
  ./run.sh --cli -p /dev/ttyUSB0 --sensors
  ./run.sh --cli -p /dev/ttyUSB0 --diff EF518
  ```
  *(Na Windows použijte `spectra.exe --cli ...`.)*

---

## 2. Připojení kávovaru (a bezpečnost)

> [!CAUTION]
> **POZOR NA ELEKTRICKOU BEZPEČNOST**
> U řady kávovarů není servisní konektor uvnitř stroje oddělený od elektrické sítě 230 V!
> - Používáte-li **originální optický skener JURA (N 010)**, připojení je světelné (optické) a bezpečné.
> - Používáte-li **USB-UART kabel přímo do 4pinového konektoru na desce**, **VŽDY** mezi počítač a převodník zapojte **galvanický USB izolátor (např. ADuM3160 / ADuM4160)** a nikdy se nedotýkejte odkrytých pinů, když je kávovar v zásuvce! Červený napájecí drát `+5V` (pin 4) vůbec nepřipojujte.

### Postup připojení (USB kabel nebo bezdrátové BLE)
1. **Kabelové připojení (`USB`):** Připojte optický skener Jura N 010, izolovaný USB–UART převodník nebo servisní kabel **Nivona RJ12** (binární rámcovaný protokol s automatickou detekcí rychlosti **`9600` / `38400` baud**, pamětí 2048 slov a 16blokovými diagnostickými balíčky). Zapněte kávovar a v horní liště ponechte přepínač **`USB`**, poté vyberte port (`COM3` na Windows, `/dev/ttyUSB0` na Linuxu).
2. **Bezdrátové připojení (`BLE`):** V horní liště přepněte **`USB` | `BLE`** na **`BLE`** (skenuje `/api/ports?ble=1`):
   - **Nivona BLE (`ble://<adresa>`):** Párování **Just-Works**, bezpečné čtení živé telemetrie, nápojů, údržby i počitadel závad (`HR 500..504`), přičemž výdej kávy a zápis jsou přísně blokovány.
   - **Jura Smart Connect BLE (`ble://jura:<adresa>`):** Bezdrátový GATT přenos **BlueFrog** pouze pro čtení diagnostiky se striktním zákazem zápisu.

### Nemáte teď kávovar u sebe? Vyzkoušejte DEMO
SPECTRA obsahuje **11 kabelových demo modelů** (v režimu `USB`: např. `Jura Impressa XJ5`, `Z6`, `S8`, `S8 Smart Connect`, `WE8`, `E8`, `ENA 7`, `Z10`, `Nivona NICR768`, `Lamanti-KL X680C`, `Lamanti-JN JL300`) a **2 bezdrátové BLE demo profily** (v režimu `BLE`: `ble://demo` a `ble://jura:demo`). Vyberte libovolný z nich a klikněte na **`⚡ NAČÍST STROJ`**.

---

## 3. Základní používání programu

Po připojení portu se v horní části okna ihned začnou automaticky aktualizovat živé údaje:
- **Horizontální pruh 9 kartiček** ukazuje aktuální teplotu ohřívače, stav nádržky na vodu, odkapní misky, zásobníku zrn, průtok vody a celkový počet káv.

### Nejdůležitější tlačítka v horní liště
- **`USB` | `BLE` přepínač & seznam portů** — přepíná hledání mezi kabelovými porty (`/api/ports`) a bezdrátovými Bluetooth LE stroji (`/api/ports?ble=1`).
- **`OBNOVIT`** — okamžitě jednou načte aktuální stav senzorů.
- **`SLEDUJI` / `SPUSTIT SLEDOVÁNÍ`** — zapíná nebo pozastavuje průběžné živé sledování teplot a spínačů (každou vteřinu).
- **`⚡ NAČÍST STROJ`** — **nejdůležitější tlačítko!** Přečte z paměti kávovaru kompletní historii nápojů (512 slov u Jura, 2048 slov / 16 bloků u Nivona), počty čištění/odvápnění, sériové číslo a případné závady.
- **`ODPOJIT`** — bezpečně uvolní sériový nebo BLE port, zastaví živé sledování a umožní ponechat nebo vymazat načtená data.
- **`PROTOKOL` & `EXPORTOVAT`** — vytvoří přehledný servisní protokol připravený k tisku / PDF (s automatickým uložením do lokálního fulltextového archivu `SQLite WAL + FTS5`) nebo uloží data do `.json`, `.csv`, `.txt` či kompletního diagnostického balíčku (včetně 16blokových balíčků Nivona).
- **`AKTUALIZACE` (`UPDATE`) & `OFFSET DB`** — ověří dostupnost novější verze SPECTRA (s kontrolou SHA-256) nebo stáhne digitálně podepsané (Ed25519) aktualizace paměťových map kávovarů bez nutnosti přeinstalace programu.
- **`AI: VYP` / `AI: ZAP`** — hlavní vypínač místní umělé inteligence (`llama.cpp` na `127.0.0.1:11435`, ve výchozím stavu vypnuto, aby šetřila paměť počítače).
- **`NASTAVENÍ`** — otevírá okno nastavení (jazyk, stahování AI modelů, knihovna **224 katalogizovaných kávovarů**, opravy počitadel, GitHub).

### Přehled hlavních záložek
- **`01 // PŘEHLED`** — hlavní stránka: celkové hodnocení zdraví kávovaru (0–100), tlačítko **`SPUSTIT ŽIVOU KONTROLU ZDRAVÍ`** na vyžádání (rychlé vyčtení paměti EEPROM nezdržuje živé skenování senzorů), automatická doporučení (např. kdy odvápnit), kontrolní seznam pro technika, **AI diagnostika** a **oprava špatných počitadel**.
- **`02 // SENZORY A OSCILOSKOP`** — **vícetopologické digitální dvojče** (přizpůsobí se modelům Jura Single/Dual/Smart Connect, Nivona RJ12/BLE, Kalerm a Jetinno), živý graf teploty v čase a seznam všech spínačů a bezpečnostních testů.
- **`03 // NÁPOJE`** — tabulka všech druhů nápojů (Espresso, Káva, Cappuccino…) s přesnými počty a procentuálním podílem.
- **`04 // ÚDRŽBA`** — přehled cyklů čištění, odvápnění, stavu vodního filtru CLARIS, univerzálních ukazatelů opotřebení (`100 %` = nutná údržba) a **Rozšířené mechanické telemetrie** (provozní hodiny, doba běhu mlýnku, objem vody v litrech, zapnutí, inicializace spařovací jednotky a tvrdost vody).
- **`05 // VÝSTRAHY`** — aktuální blokace (chybějící miska, prázdná nádržka) a historické chybové čítače vyčtené z EEPROM.
- **`06 // IDENTITA`** — přesný název modelu, verze firmwaru hlavní desky (`TY:`) i displeje (`TY$:`) s ověřením kompatibility (**Board Interlock**), sériové číslo a **Snímek nastavení stroje (EEPROM)** (jazyk, auto-vypnutí, filtr CLARIS, tvrdost vody, úsporný režim, proplachy, jas a platby MDB).
- **`07 // PŘÍKAZOVÁ KONZOLE`** *(pokročilý nástroj)* — přímé čtecí příkazy pro Jura (`TY:`, `HZ:`, `CS:`, `IC:`, `RT:`) i binární čtecí příkazy Nivona (`SVE`, `SF`, `SEL`, `SEQ`, `SER`, `SMA`, `SMI`) s přísným odmítáním jakéhokoli zápisu.
- **`08 // MEM MAPPER`** *(pokročilý nástroj)* — 512slovné (Jura) a 2048slovné (Nivona) mapy EEPROM ve 3 podzáložkách (**`01 // EEPROM REGISTER MATRIX`** včetně Diff a AI vysvětlení **`✦ Explain Diff`**, **`02 // RAW SENSOR WIRE TELEMETRY & MAPPER`** a **`03 // GUIDED HARDWARE PROBE`** pro interaktivní mapování spínačů a sdílení přes **`Contribute Sensor Map`**).
- **`09 // INSPEKTOR FIRMWARU`** *(pokročilý nástroj)* — analýza HMI firmwaru (`.elf`, `.apk`, `.bin`) s automatickým skenováním složky **`~/Downloads`**, detekcí podpisů **`RSA-2048`** a 3 podzáložkami (**Audit Findings**, **3-Tier Offline AI Semantic Audit**, **Phrase / Pointer Explorer**).

---

## 4. Připojení a zapnutí lokální AI

<p align="center">
  <img src="images/spectra_ai_and_offset_calibration.svg" alt="Lokální AI a oprava offsetů ve SPECTRA" width="100%">
</p>

SPECTRA používá **lokální umělou inteligenci (AI)** postavenou přímo na přenosném enginu **`llama.cpp` (`llama-server b12927`)** (`127.0.0.1:11435` s automatickým využitím Vulkan GPU nebo CPU) a modelech **Google Gemma 3 / Gemma 4**.
- **Nic se nikam neodesílá** — vaše data zůstávají u vás a AI funguje i bez internetu (jakmile jednou stáhnete model).
- **Nepotřebujete nic instalovat ručně** (ani Ollama) — SPECTRA si ověřený engine i model (SHA-256) stáhne a nastaví sama do své vlastní složky.
- **Ve výchozím stavu je AI vypnutá** (`0 MB RAM`), aby nezpomalovala slabší notebooky.

### Krok 1: Stažení AI modelu (stačí udělat jen jednou)
1. Klikněte v horní liště na **`NASTAVENÍ`** (zůstáváte v první záložce **`Lokální AI a modely`**).
2. V dolní části vyberte jeden z přednastavených modelů Google Gemma podle toho, kolik má váš počítač operační paměti (RAM):
   - **`gemma3:1b`** *(~770 MB, stačí 4 GB+ RAM)* — nejlehčí a velmi rychlý model pro textovou diagnostiku a souhrny pro zákazníka v češtině.
   - **`gemma3:4b (Vision)`** *(~3,2 GB, pro počítače s 8 GB+ RAM)* — **umí číst obrázky a snímky obrazovky** (skvělé, pokud chcete opravovat počitadla jen z fotky aplikace J.O.E. nebo displeje!).
   - **`gemma4:e2b (Vision)`** *(~3,9 GB, 8 GB+ RAM)* — moderní rychlý multimodální model nové generace (text + fotky, 128K kontext).
   - **`gemma4:e4b (Vision)`** *(~5,7 GB, 16 GB+ RAM / >=8 GB VRAM)* — ještě přesnější čtení fotek LCD/PCB a česká/německá diagnostika.
   - **`gemma4:26b` / `gemma4:31b`** *(pracovní stanice s 24–32 GB+ RAM)* — špičková přesnost pro náročné analýzy.
3. Klikněte na **`Stáhnout model`**.
4. Program sám projde 3 kroky (stažení přenosného enginu `llama.cpp`, stažení a ověření modelu GGUF, spuštění na `127.0.0.1:11435`) a ukáže přehledný ukazatel průběhu v procentech.
5. V rozbalovacím seznamu **`Výchozí AI model`** zkontrolujte, že je vybraný váš stažený model.
6. Doporučujeme nechat zaškrtnutou volbu **`Automaticky uvolnit model z paměti RAM ihned po dokončení každé úlohy`** — počítač tak zůstane svižný.
7. **Benchmark, ochrana slabších CPU a Deep Reasoning:**
   - Tlačítkem **`Run Speed Benchmark`** změříte skutečnou rychlost (`tok/s`) a program automaticky nastaví časové limity pro váš hardware.
   - **4minutová ochrana pomalého CPU:** Na slabších CPU noteboocích SPECTRA zobrazí upozornění po 4 minutách výpočtu s jasnou volbou **Zrušit / Pokračovat**.
   - **Přepínač Deep Reasoning** *(Gemma 4, ve výchozím stavu VYP)*: Povoluje hluboké uvažování (limit 1024 tokenů) pro složitou analýzu EEPROM bez restartu enginu.
   - **Automatická aktualizace GGUF modelů:** Volitelná možnost udržovat stažené ověřené modely aktuální.

### Krok 2: Zapnutí AI a použití v praxi
1. Zapněte AI tlačítkem **`ZAPNOUT LOKÁLNÍ AI`** v nastavení (nebo v horní liště klikněte na **`AI: VYP`** → změní se na **`AI: ZAP`**).
2. Připojte kávovar a klikněte na **`⚡ NAČÍST STROJ`**.
3. Přejděte na záložku **`01 // PŘEHLED`** a v bloku **`LOKÁLNÍ AI DIAGNOSTIKA, SOUHRN A OPRAVA OFFSETŮ`** můžete kliknout na:
   - **`🧠 SPUSTIT AI DIAGNOSTIKU`** — AI zhodnotí teploty, závady a opotřebení a navrhne konkrétní postup kontroly.
   - **`📝 VYGENEROVAT SOUHRN PRO ZÁKAZNÍKA`** — AI napíše lidskou, srozumitelnou zprávu bez technických kódů, kterou můžete kliknutím na **`📄 PROTOKOL + AI SOUHRN`** vložit přímo do tiskového servisního listu.
4. Až práci dokončíte, můžete AI zase jedním kliknutím na **`AI: ZAP`** vypnout a uvolnit tak veškerou paměť počítače.

---

## 5. Oprava špatných počitadel pomocí AI (Kalibrace offsetů)

Některé novější nebo méně obvyklé verze firmwaru kávovarů mají čísla nápojů uložená na jiných místech v paměti. Poznáte to tak, že SPECTRA po načtení stroje ukazuje u některého nápoje nulu (přitom víte, že se připravil), nebo jsou počty prohozené.

SPECTRA vám umožní **tato počitadla během pár minut opravit**, aniž byste museli umět programovat:

### Krok 1: Získejte správná čísla (CSV nebo obrázek)
Připravte si vzor se správnými počty nápojů z vašeho kávovaru:
- **Možnost A (CSV soubor):** Exportujte statistiky z mobilní aplikace **J.O.E.** (Jura Operating Experience) nebo ze staršího servisního programu ve formátu `.csv` / `.txt`.
- **Možnost B (Obrázek / Screenshot):** Udělejte snímek obrazovky nebo fotku displeje/aplikace J.O.E., kde jsou vidět správné počty nápojů. *(Pro čtení z obrázku mějte stažený model **`gemma3:4b (Vision)`** z kapitoly 4.)*

### Krok 2: Načtěte paměť kávovaru
1. Připojte kávovar (nebo zvolte `DEMO`) a klikněte v horní liště na **`⚡ NAČÍST STROJ`**.
2. Ujistěte se, že máte zapnutou **AI** (tlačítko nahoře svítí **`AI: ZAP`**).

### Krok 3: Nahrajte soubor a spusťte kalibraci
1. Otevřete záložku **`01 // PŘEHLED`**.
2. Najděte sekci **`Špatná počitadla? Opravit offsety stroje (J.O.E. / CSV nebo screenshot)`**.
3. Klikněte na **`Nahrát CSV / Screenshot (.csv, .png, .jpg)`** a vyberte váš připravený soubor nebo obrázek.
4. Klikněte na oranžové tlačítko **`KALIBROVAT OFFSETY`**.
5. SPECTRA prohledá celou paměť kávovaru, najde, kde jsou jednotlivé nápoje a údržba skutečně uložené, a ukáže vám náhled:
   - kolik nápojů a položek údržby se podařilo přesně spárovat,
   - porovnání **`Celkem příprav: Původní → Opraveno`**.

### Krok 4: Použijte opravu hned u sebe
1. Zkontrolujte náhled výsledků. Pokud čísla sedí s vaší předlohou, klikněte na zelené tlačítko **`POUŽÍT LOKÁLNĚ HNED`**.
2. Počitadla v celém programu (horní kartičky, záložka `03 // NÁPOJE` i `04 // ÚDRŽBA`) se **okamžitě opraví** a nastavení se trvale uloží do vašeho počítače.

### Jak opravu kdykoli vrátit nebo přenést na jiný počítač
1. Otevřete **`NASTAVENÍ`**.
2. V záložce **`Vlastní úpravy a kalibrace`** vidíte všechny své uložené opravy a tlačítkem **`Vrátit původní`** je můžete kdykoli smazat.
3. V záložce **`Knihovna kávovarů`** můžete opravený profil uložit do souboru přes **`Export JSON`** nebo nahrát opravu od kolegy přes **`Importovat záplatu (.json)`**.
4. Pokud chcete pomoct i ostatním uživatelům SPECTRA, klikněte po kalibraci na **`ODESLAT OPRAVU KOMUNITĚ`** (vyžaduje připojení GitHubu v další kapitole) nebo jim pošlete uložený `.json` soubor.

---

## 6. Sdílení opravy přes GitHub (nepovinné)

<p align="center">
  <img src="images/spectra_github_connect.svg" alt="Připojení GitHub účtu ve SPECTRA" width="100%">
</p>

> [!NOTE]
> **GitHub vůbec nepotřebujete**, pokud chcete program jen používat u sebe, tisknout protokoly a opravovat si počitadla lokálně. SPECTRA nikdy nic nikam neposílá automaticky na pozadí.

Pokud chcete jedním kliknutím posílat ověřené opravy počitadel nebo diagnostické balíčky do komunitního repozitáře **`Pr0xyA-91/spectra-captures`**:
1. Otevřete **`NASTAVENÍ` → `Připojení GitHubu`**.
2. Pokud je dostupné tlačítko **`Přihlásit se přes kód zařízení GitHub (prohlížeč)`**, klikněte na něj, zkopírujte 8znakový kód a potvrďte ho v prohlížeči.
3. Nebo použijte **Personal Access Token (PAT)**:
   - Na GitHubu v *Settings → Developer settings → Personal access tokens → Tokens (classic)* vytvořte token s právy **`public_repo`** a **`gist`**.
   - Vložte ho do políčka v `NASTAVENÍ` a klikněte na **`Připojit`**.
4. Váš token je uložen bezpečně přímo v systémové klíčence počítače.

---

## 7. Časté potíže a rychlá pomoc

| Situace / Problém | Jednoduché řešení |
|---|---|
| **Program nevidí připojený kabel / port** | Zkontrolujte, že nemáte otevřený jiný servisní program (Jura SW, PuTTY apod.), který by port blokoval. Klikněte na ikonu obnovení vedle seznamu portů. |
| **Záložky Nápoje / Údržba jsou prázdné** | Je potřeba nejprve kliknout na **`⚡ NAČÍST STROJ`** v horní liště — živé sledování čte jen teploty a spínače, historii čte až toto tlačítko. |
| **Kalibrace ze screenshotu hlásí chybu Vision modelu** | Otevřete **`NASTAVENÍ → Lokální AI a modely`**, stáhněte model **`gemma3:4b`**, vyberte ho jako výchozí a zkuste kalibraci znovu. |
| **Počítač je při spuštěné AI pomalý** | Zkontrolujte v `NASTAVENÍ`, že máte vybraný lehký model (`gemma3:1b` nebo `gemma3:4b`) a zaškrtnuté automatické uvolnění z RAM po dokončení úlohy. Když AI nepotřebujete, klikněte na **`AI: ZAP`** pro její vypnutí. |
| **Chci vrátit původní (tovární) počitadla před opravou** | Otevřete **`NASTAVENÍ → Vlastní úpravy a kalibrace`** a u příslušného stroje klikněte na **`Vrátit původní`**. |
| **Potřebuji zjistit, proč něco hlásí chybu** | Klikněte na malou ikonu broučka **`🐞`** v pravém horním rohu — otevře se okno s podrobným záznamem událostí, který můžete jedním kliknutím zkopírovat. |

### Umístění konfiguračních souborů a dat

| Položka | Umístění ve Windows | Umístění v Linuxu |
|---|---|---|
| Instalační složka *(balíček)* | `%LOCALAPPDATA%\Programs\SPECTRA\` | Složka repozitáře |
| Stav okna a rozhraní | `%APPDATA%\SPECTRA\window_state.json` | `~/.config/spectra/window_state.json` |
| GitHub token / přihlášení | `%APPDATA%\SPECTRA\github_auth.json` (+ systémová klíčenka) | `~/.config/spectra/github_auth.json` (+ klíčenka) |
| Lokální opravy offsetů | `~/.config/spectra/eeprom_overrides.json` | `~/.config/spectra/eeprom_overrides.json` |
| Přenosný engine `llama.cpp` | `%LOCALAPPDATA%\SPECTRA\llama-cpp\` | `~/.local/share/spectra/llama-cpp/` |
| Stažené modely GGUF | `%LOCALAPPDATA%\SPECTRA\models\` | `~/.local/share/spectra/models/` |
| Archiv protokolů (`SQLite`) | `%APPDATA%\SPECTRA\reports.db` | `~/.local/share/spectra/reports.db` |
| Cache podepsané DB offsetů | `%APPDATA%\SPECTRA\offset_db\` | `~/.config/spectra/offset_db/` |
