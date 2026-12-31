# JPEG Fixer

[English](README.md) | Polski

Eksperymentalna aplikacja Windows do porównywania prób rekonstrukcji uszkodzonych zdjęć JPEG. Pracuje lokalnie, bez wysyłania zdjęć przez internet.

## Jak wygląda aplikacja

Poniższe zrzuty pokazują rzeczywiste uszkodzone zdjęcia i automatyczne próby ich naprawy. Nazwy plików na zrzutach zastąpiono przykładowymi. Wyniki są przybliżone i mogą zawierać artefakty; nie gwarantują odzyskania utraconych danych.

![Zdjęcie rynku przed próbą naprawy i po niej](docs/screenshots/example-photo-1-pl.png)

![Zdjęcie wnętrza przed próbą naprawy i po niej](docs/screenshots/example-photo-2-pl.png)

<details>
<summary>Interfejs z wygenerowaną grafiką</summary>

![Interfejs JPEG Fixer z wygenerowaną grafiką](docs/screenshots/interface-pl.png)

</details>

## Język

Interfejs uruchamia się obecnie po polsku. Wybierz **English** z listy **English / Polski** na górze okna, między przyciskami **Cofnij** i **Zapisz wynik**, aby natychmiast zmienić język bez utraty zmian. Wybór obowiązuje do zamknięcia aplikacji. Raport wsadowy używa języka wybranego na początku przetwarzania. Dalsza instrukcja zakłada wybór języka polskiego.

## Instalacja i uruchomienie od zera w Windows

Gotowy plik [JPEG_Fixer.exe](JPEG_Fixer.exe) uruchamia aplikację bezpośrednio w systemie Windows — bez otwierania konsoli i bez osobnego uruchamiania Pythona. Obecna wersja została sprawdzona na Windows z Pythonem 3.15.3.

Plik EXE możesz pobrać z wydania GitHub lub zbudować ponownie ze źródeł:

```powershell
.\build_exe.ps1
```

Skrypt instaluje PyInstaller i tworzy plik `JPEG_Fixer.exe` w katalogu projektu.

### Uruchamianie ze źródeł

1. **Zainstaluj Python 3.10 lub nowszy.** Pobierz instalator ze [strony Pythona dla Windows](https://www.python.org/downloads/windows/) i uruchom go. Zainstaluj również `pip`, launcher `py` oraz Tcl/Tk (`tkinter`), jeśli instalator pozwala wybrać te składniki. Po instalacji otwórz nowy PowerShell i sprawdź wersję:

   ```powershell
   py --version
   ```

2. **Pobierz projekt.** Na stronie repozytorium GitHub wybierz **Code → Download ZIP**, a następnie rozpakuj archiwum. Git nie jest wymagany do uruchomienia.

3. **Otwórz PowerShell w katalogu projektu.** W Eksploratorze plików przejdź do rozpakowanego folderu zawierającego `app.py` i `requirements.txt`. Kliknij pasek adresu, wpisz `powershell` i naciśnij Enter.

4. **Utwórz lokalne środowisko i zainstaluj zależności.** W otwartym PowerShellu wpisz kolejno:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   Pobierane są biblioteki NumPy i Pillow. Nie trzeba aktywować środowiska ani zmieniać ustawień wykonywania skryptów PowerShell.

5. **Uruchom aplikację:**

   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```

Przy kolejnych uruchomieniach otwórz PowerShell w tym samym katalogu i ponownie wykonaj tylko ostatnie polecenie.

### Problemy z instalacją

- Jeśli `py` nie jest rozpoznawane, zamknij i ponownie otwórz PowerShell. Jeśli polecenie `python --version` działa i pokazuje wersję co najmniej 3.10, użyj `python -m venv .venv` zamiast `py -m venv .venv`; pozostałe polecenia pozostają bez zmian. W przeciwnym razie popraw instalację Pythona i launchera.
- Jeśli instalacja zależności się nie powiedzie, sprawdź połączenie z internetem i upewnij się, że terminal jest otwarty w katalogu z `requirements.txt`.
- Jeśli brakuje Tkintera, uruchom `.\.venv\Scripts\python.exe -m tkinter`. Jeśli nie otworzy się okno testowe, zmodyfikuj lub zainstaluj ponownie Pythona z obsługą Tcl/Tk, a następnie utwórz środowisko `.venv` ponownie.

### Pierwsze użycie

Wybierz **Otwórz zdjęcie** lub **Otwórz folder**. Aplikacja automatycznie analizuje zdjęcie i pokazuje próbę naprawy obok oryginału. Nad podglądem wybierzesz wariant wyniku i sposób wyrównania, a pod nim znajdziesz narzędzia edycji pasów i powiększenia. Strzałki obok przycisku folderu przechodzą między zdjęciami, a licznik pokazuje pozycję w folderze. Wybrany wariant zapisz przyciskiem **Zapisz wynik**; domyślnie powstaje nowy JPEG z takim samym rozszerzeniem jak oryginał. Można też wybrać PNG, wpisując rozszerzenie `.png`.

Przy **Wyrównanie — orientacja pasów** wybierz **Automatycznie**, **Poziome** lub **Pionowe**. Kierunek odnosi się do zdjęcia widocznego po obrocie EXIF. Tryb automatyczny heurystycznie porównuje obie osie i może się pomylić; wybraną orientację pokazuje komunikat po analizie. Zmiana ponownie analizuje zdjęcie, a przed utratą ręcznych zmian i historii cofania wymaga potwierdzenia. Wybór obowiązuje także przy przechodzeniu między zdjęciami.

### Zdjęcie referencyjne

Otwórz uszkodzone zdjęcie lub folder, a następnie wybierz **Wybierz referencję** i wskaż poprawny JPEG z tego samego aparatu, najlepiej o takich samych ustawieniach i rozdzielczości. Możesz to zrobić także wtedy, gdy otwarcie uszkodzonego zdjęcia zakończyło się błędem. Aplikacja spróbuje użyć tablic JPEG z referencji, zachowując dane obrazu uszkodzonego zdjęcia. Referencja obowiązuje podczas przechodzenia po otwartym folderze; przycisk **Usuń referencję** wraca do zwykłej analizy. Otwarcie nowego zdjęcia lub folderu usuwa wybór referencji. Naprawa wsadowa folderu nie korzysta z referencji.

Wymiary są pobierane z uszkodzonego nagłówka, jeśli dostępne i zgodne, w przeciwnym razie z referencji; aplikacja informuje o tym nad podglądem. Jeśli oryginału nie można odczytać, lewy podgląd jest pusty i oznaczony jako niedostępny. Metadane referencji nie są kopiowane. Jeśli nie da się jednoznacznie znaleźć skanu lub nagłówki są niezgodne, próba zostanie odrzucona. Zgodne identyfikatory i próbkowanie nie gwarantują poprawnych tablic ani treści: różne ustawienia aparatu mogą powodować artefakty i błędne kolory. Jeżeli wymiary lub tablice pochodzą z referencji, wynik może być nieprawidłowy mimo otwarcia. Oryginały obu plików pozostają bez zmian.

Przycisk **Napraw folder** otwiera formularz wyboru istniejącego folderu ze zdjęciami i folderu na wyniki. Po kliknięciu **Rozpocznij** pasek pokazuje liczbę ukończonych plików, a komunikat nazwę aktualnie przetwarzanego zdjęcia. Analiza pojedynczego zdjęcia może potrwać dłużej, więc pasek nie przesuwa się w jej trakcie.

![Formularz naprawy folderu](docs/screenshots/batch-pl.png)

Formularz ma osobny wybór orientacji pasów: automatycznej, poziomej lub pionowej. Dotyczy wykrywania i naprawy każdego zdjęcia, również bez dodatkowego wyrównania; raport podaje wybraną przez analizę orientację. Opcji nie można zmienić podczas przetwarzania.

Opcjonalne **Czułe wykrywanie pasów (eksperymentalne)** sprawdza każdy wiersz zamiast co 8 pikseli, aby znaleźć przesunięcia wypadające poza standardową siatką. Może wykryć dodatkowe granice, ale nadal wymaga potwierdzenia nieciągłości; domyślnie jest wyłączone.

Opcja **Wyrównaj automatycznie wykryte pasy** jest domyślnie zaznaczona. Aplikacja dodatkowo dopasowuje wykryte pasy, tak jak przycisk **Wyrównaj całe zdjęcie** dla pojedynczego zdjęcia. Raport podaje łączną liczbę zmian fragmentów prowadzących do wyniku oraz liczbę pominiętych fragmentów, w tym nieruchomy fragment odniesienia. Dopasowanie jest przybliżone i może pominąć niepewne fragmenty lub wprowadzić artefakty.

Jeśli folder wynikowy zawiera już pliki o nazwach wyników dla wybranych zdjęć, przed rozpoczęciem pojawi się pytanie: **Zamień** nadpisuje istniejące wyniki, **Pomiń** pomija je, **Zachowaj** zapisuje nowy wynik pod kolejną nazwą, np. `zdjęcie_auto (1).jpg`, a **Anuluj** przerywa bez zmian. Pliki źródłowe nie są nadpisywane, również gdy foldery są takie same.

Przy wykrywaniu zawiniętych marginesów odrzucane są odosobnione przesunięcia niespójne z dominującym przesunięciem sąsiednich fragmentów.

Dodatkowe automatyczne wyrównanie sprawdza ciągłość szwów; gdy wyjściowa ciągłość jest słaba, a kandydat ją pogarsza, program odrzuca tę zmianę i zachowuje bezpieczniejszy wynik.

Opcja **Rekonstrukcja eksperymentalna** uruchamia ten sam dodatkowy wariant co w podglądzie pojedynczego zdjęcia. Jest domyślnie wyłączona. Wariant ten najpierw wykonuje kontekstowe wyrównanie całego zdjęcia, a następnie dodatkowe poprawki, również jeśli opcja osobnego wyrównania jest wyłączona. Raport zawiera liczbę zmian pasów, korekt kolorów i interpolowanych wierszy. Plik bez wykrytych granic pasów może zostać zapisany, jeśli eksperymentalnie wyrównano fragment lub interpolowano pusty fragment. Wynik z interpolowanymi wierszami jest oznaczony ostrzeżeniem.

Eksperymentalne wyrównanie jest odrzucane, gdy wyraźnie pogarsza ciągłość na wcześniej dobrze dopasowanej granicy; raport informuje wtedy, że zachowano bezpieczniejszy wynik bazowy. Jest to zabezpieczenie przed częścią błędnych dopasowań, nie gwarancja poprawy każdego zdjęcia.

Wyniki są zapisywane na bieżąco we wskazanym folderze, z sufiksem `_auto` i oryginalnym rozszerzeniem JPEG. Tam też powstaje raport CSV. **Zatrzymaj** kończy i zapisuje bieżące zdjęcie, nie rozpoczyna kolejnego i pozostawia częściowy raport. Zamknięcie formularza podczas pracy również zleca zatrzymanie; można go zamknąć po zakończeniu bieżącego zdjęcia.

Po zakończeniu lub zatrzymaniu wybierz **Pokaż raport**, aby zobaczyć status, plik wynikowy i szczegóły każdego zdjęcia. Kliknięcie wiersza pokazuje pełny opis; filtr pozwala wyświetlić błędy, ostrzeżenia, pliki pominięte i nieprzetworzone. Jeśli wynik zapisano mimo wykrytych ograniczeń lub możliwej utraty szczegółów, jest oznaczony jako „zapisano z ostrzeżeniem”. Lista nieprzetworzonych plików znajduje się również w raporcie CSV. Zapis wyniku nie potwierdza prawidłowej rekonstrukcji — zdjęcia trzeba ocenić wizualnie, również te bez ostrzeżeń.

Pliki bez wykrytych granic pasów i bez innych zastosowanych poprawek są kopiowane do folderu wynikowego pod oryginalną nazwą, bez ponownej kompresji; przy opcji **Zachowaj** kolidująca kopia dostaje kolejny numer. W raporcie mają status „przeniesiono”; oryginały pozostają na miejscu. Jeśli analiza napotkała ograniczenia, status zawiera także ostrzeżenie. Brak wykrytych pasów nie gwarantuje, że zdjęcie jest nieuszkodzone. Istniejące pliki wynikowe są domyślnie pomijane, chyba że wybrano ich zamianę lub zachowanie obu wersji. Podsumowanie „zapisano lub przeniesiono” obejmuje oba rodzaje wyników. Błędy i ograniczenia są zapisywane w raporcie. Przetwarzany jest tylko wybrany folder, bez podfolderów.

### Rekonstrukcja eksperymentalna

W sekcji **Porównaj wynik** wybierz **Eksperymentalna**. Obliczenia odbywają się lokalnie i mogą potrwać dłużej; gotowy wariant można porównać i zapisać. Jest wyliczany z automatycznej naprawy i kontekstowego wyrównania, a nie z ręcznych poprawek. Aplikacja porównuje struktury na granicach wykrytych pasów, szukając przesunięć w obu kierunkach do 2048 pikseli i nie więcej niż 40% szerokości. Sąsiednie pasy, które już do siebie pasują, mogą zostać przesunięte razem. Jeśli oryginalny JPEG zawiera zgodną miniaturę EXIF, aplikacja wykorzystuje ją dodatkowo jako orientacyjny wzorzec do wyrównania krótkich fragmentów, także poza wykrytymi granicami. Przesuwane są piksele pełnego zdjęcia; miniatura nie zastępuje szczegółów obrazu. Niepewne dopasowania są pomijane, a przy braku zgodnej miniatury ten etap nie jest wykonywany. Aplikacja ostrożnie koryguje też kolor na podobnych granicach i może interpolować krótkie, wyraźnie puste wiersze pomiędzy podobnymi fragmentami obrazu.

Interpolacja **wymyśla przybliżoną treść** na podstawie otoczenia — nie odzyskuje oryginalnych danych. Algorytm może przeoczyć uszkodzenia, zmienić poprawny fragment albo pogorszyć wygląd zdjęcia. Nie gwarantuje lepszego wyniku ani odzyskania brakujących szczegółów. Porównaj warianty i zachowaj oryginał.

### Ręczne przesuwanie

Kliknij wykryty pas na dowolnym podglądzie lub wybierz go z listy. Przerywane linie na oryginale oznaczają wykryte granice. Przeciągnij pas myszą albo przesuń suwak; po puszczeniu aplikacja przeliczy wynik. Możesz też wpisać dokładne przesunięcie w pikselach i nacisnąć **Zastosuj**. Pasy przesuwają się wzdłuż swojej osi; znak przesunięcia zależy od roboczego układu danych i obrotu EXIF. Podczas przeciągania wyświetlany jest przybliżony podgląd, a wynik jest przeliczany po puszczeniu.

W dalszym opisie „wiersze” i „szerokość” oznaczają odpowiednie osie robocze: dla pasów pionowych na ekranie odpowiadają one kolumnom i wysokości zdjęcia. Przyciski **Góra/Dół** zmieniają końce zaznaczenia w tym układzie, więc mogą odpowiadać jego bokom.

Przycisk **Nawigacja - skróty** otwiera okno z opisem skrótów klawiaturowych, zaznaczania i nawigacji myszą.

**Ctrl+A** zaznacza całe zdjęcie. Kliknięcie lewym lub prawym przyciskiem poza zdjęciem odznacza wszystkie zakresy, jeśli jest oddalone od krawędzi o co najmniej 10 pikseli ekranu. Bliżej krawędzi zaznaczany jest wiersz (lub kolumna, zależnie od orientacji) najbliższego piksela zdjęcia.

Domyślnie do ręcznej edycji wybierane są **wykryte pasy**. Przycisk **Pasy: wykryte / małe** przełącza między nimi a podziałem na fragmenty do 32 wierszy, bez zmieniania automatycznej korekty; wcześniejsze ręczne granice są zachowywane. Zmiana trybu nie zmienia bieżącego zaznaczenia. Przytrzymaj **Ctrl** i kliknij lewym przyciskiem kolejny fragment, aby go dodać lub odznaczyć. Można w ten sposób wybrać także rozłączne fragmenty. Ręczne przesuwanie i wyrównanie zaznaczenia obejmują tylko wybrane zakresy, z zachowaniem wcześniejszych różnic przesunięcia.

Przytrzymaj **prawy przycisk myszy** na dowolnym podglądzie i przeciągnij od początku do końca wybranego obszaru, aby zaznaczyć wiersze na całej szerokości zdjęcia, również przez kilka pasów. Zaznaczenie na lewym podglądzie ma żółty wzór. Możesz przeciągać w obie strony. Następnie przesuń zaznaczenie lewym przyciskiem, suwakiem lub wpisując wartość. Przy obrocie EXIF wiersze mogą przebiegać pionowo na ekranie.

**Podwójne kliknięcie prawym przyciskiem** dzieli większy pas w miejscu wskazanego wiersza lub kolumny. W menu przy kursorze wybierz, do której części dołączyć pasek 1 px: do góry/do dołu albo w lewo/w prawo, zależnie od orientacji widocznej na ekranie. Po wyborze zaznaczona jest cała wskazana część; niedostępny kierunek jest wyłączony, jeśli pozostawiłby pusty pas. **Anuluj** pozostawia podział bez zmian. Podział nie przesuwa pikseli i można go cofnąć przez **Ctrl+Z**. Ręczna granica pozostaje dostępna również po dalszym przesuwaniu i zmianie trybu pasów.

Zaznacz dokładnie dwa pełne sąsiadujące pasy, np. klikając pierwszy lewym przyciskiem, a drugi z wciśniętym **Ctrl**. Kliknij środkowym przyciskiem wewnątrz zaznaczenia, aby połączyć je w jeden blok. Wygląd obrazu i wcześniejsze różnice przesunięć pozostają bez zmian, a kolejne przesunięcie działa na cały blok. Połączenie można cofnąć przez **Ctrl+Z** lub ponownie podzielić pas.

Możesz też przytrzymać **Shift** i przeciągnąć lewym przyciskiem od początku do końca zakresu. **Shift + kliknięcie** zaznacza wiersze od ostatniego punktu zaznaczenia do klikniętego miejsca; kolejne kliknięcia z Shiftem zachowują ten punkt. Bez wcześniejszego zaznaczenia wybierany jest jeden wiersz.

Przytrzymanie **Ctrl** podczas zaznaczania prawym przyciskiem lub **Ctrl + Shift** podczas przeciągania lewym przełącza zaznaczenie przeciągniętych wierszy: niezaznaczone dodaje, a zaznaczone odznacza. Żółta ramka oznacza aktywny zakres, a niebieskie pozostałe; przyciski **Góra/Dół** zmieniają rozmiar tylko aktywnego zakresu. Wartość suwaka odnosi się do aktywnego pasa, a jego zmiana przesuwa wszystkie zakresy o tę samą odległość.

**Wyrównaj zaznaczenie** porównuje dostępne wiersze po obu stronach każdego wybranego zakresu i szuka zgodności struktury obrazu. Pierwszy lub ostatni pas może zostać dopasowany do jedynego sąsiada. Każdy ciągły zakres przesuwa się jako całość, a rozłączne zakresy są analizowane osobno; pozostałe wiersze nie są zmieniane.

**Wyrównaj całe zdjęcie** działa niezależnie od zaznaczenia, uwzględnia wykryte granice oraz granice i przesunięcia utworzone ręcznie. Sąsiednie pasujące fragmenty są grupowane. Punktem odniesienia jest grupa zawierająca najwięcej ręcznie poprawionych wierszy albo, jeśli nie ma ręcznych zmian, największa grupa. Dopasowanie przebiega od niej w obu kierunkach. Jeśli połączenie z sąsiadem jest niepewne, dalsze fragmenty po tej stronie są pomijane do napotkania kolejnego ręcznie poprawionego fragmentu, który może stać się nowym punktem odniesienia.

Wyrównanie całego zdjęcia powtarza analizę do ustabilizowania wyniku, maksymalnie osiem razy. Jeśli wykryje cykl zmian, wybiera wariant o lepszej zgodności na granicach pasów; przy limicie przebiegów porównuje dostępne warianty. W obu przypadkach ocenia również granice wykryte w trakcie wyrównania. Jeden fragment może zostać policzony jako zmieniony więcej niż raz.

Przed dopasowaniem kontekstowym aplikacja może też rozpoznać wielokrotnie powtarzającą się krawędź zawinięcia w pobliżu marginesu i wyrównać ją do brzegu zdjęcia, również gdy przesunięcie zmienia się wewnątrz wykrytego pasa. Ta heurystyka wymaga wystarczających dowodów, nie działa dla wszystkich zdjęć i może pomylić krawędź obiektu z zawinięciem. Ręcznie połączone pasy nie są w ten sposób dzielone.

Oba przyciski chronią ręcznie przesunięte wiersze: suma późniejszych automatycznych korekt nie może oddalić ich od ostatniej pozycji ustawionej ręcznie o więcej niż 10% szerokości zdjęcia, zaokrąglone w dół do całych pikseli. Jeśli wiarygodne dopasowanie przekracza ten limit, fragment jest pomijany. Kolejna ręczna zmiana wyznacza nową pozycję odniesienia dla zmienionych wierszy. Cofanie przywraca również poprzednie punkty odniesienia; są one usuwane po otwarciu innego zdjęcia lub ponownym wczytaniu.

Zaznaczony domyślnie checkbox **Auto** obok przycisku **Wyrównaj całe zdjęcie** uruchamia po każdym ręcznym przesunięciu to samo wyrównanie całego zdjęcia co ten przycisk. Wykorzystuje również opisane wyżej punkty odniesienia i limit ochrony ręcznych zmian; może więc skorygować także ręcznie przesunięte wiersze w granicach tego limitu. Wyłączenie **Auto** pozostawia wyłącznie ręczny ruch. Ruch i jego automatyczne korekty cofa się razem. W razie błędu nie zostanie zastosowana żadna część operacji.

Obie operacje szukają przesunięć w obu kierunkach, do około 40% długości pasa lub 2048 pikseli. Nie wymagają jednolitego marginesu. Jednolite lub sprzeczne fragmenty mogą zostać pominięte; wynik jest przybliżony i nie odtwarza brakujących danych. Przesunięte piksele zawijają się na przeciwległą krawędź. Liczba zmienionych i pominiętych fragmentów pojawia się nad podglądem. Operacje zmieniają wariant ręczny, można je cofnąć i należy sprawdzić wynik przed zapisaniem.

Przyciski **Góra +/−** i **Dół +/−** rozszerzają lub zmniejszają zaznaczenie o dokładnie jeden wiersz pikseli w układzie roboczym. Zaznaczenie może zaczynać się lub kończyć wewnątrz wykrytego pasa. Po przesunięciu zmienią się wyłącznie objęte nim wiersze; ich wcześniejsze wzajemne przesunięcia pozostaną zachowane. Kliknięcie bez przeciągania wybiera pojedynczy aktualny pas. Kierunki „góra” i „dół” mogą być widoczne jako boki zdjęcia. Niebieskie linie oznaczają granice utworzone ręcznie.

Kółko myszy powiększa podgląd znajdujący się pod kursorem; drugi pozostaje dopasowany i pokazuje czerwoną ramkę widocznego fragmentu. Przeciągnij lewym przyciskiem **ramkę lub jej wnętrze**, aby przesunąć powiększony widok. Przesuwanie pasów lewym przyciskiem jest nadal dostępne poza ramką i na powiększonym podglądzie; zaznaczanie prawym przyciskiem i z użyciem Shift lub Ctrl działa również wewnątrz ramki. Przyciski **+**, **−** i **Dopasuj** zmieniają ostatnio powiększany podgląd (początkowo prawy). Przy wąskim oknie opis wybranych wierszy przechodzi pod przyciski. Maksymalne powiększenie wynosi 128-krotność dopasowania. Przy dużym powiększeniu renderowany jest tylko widoczny fragment zdjęcia. Dostępne są także paski przewijania oraz przesuwanie widoku przez przeciąganie środkowym przyciskiem myszy.

Można kolejno poprawić wiele pasów; wariant ręczny początkowo korzysta z przesunięć automatycznych. **Ctrl+Z** lub przycisk **Cofnij** cofa ostatnie ręczne przesunięcie albo automatyczne wyrównanie, maksymalnie 100 zmian. Zaznaczenie i powiększenie nie są cofane. Otwarcie innego zdjęcia lub ponowne wczytanie bieżącego usuwa historię cofania. Zapis obejmuje wybrany wariant, bez zaznaczenia.

## Ograniczenia

Automatyczna metoda próbuje korygować współczynniki jasności i kolorów przed dekodowaniem JPEG, a następnie dopasowuje pasy na podstawie podobieństwa krawędzi. Eksperymentalna korekta lokalnych zmian jasności jest domyślnie wyłączona, ponieważ może pomylić poprawną treść zdjęcia z uszkodzeniem; nie usuwa ona wszystkich pasków ani nie odtwarza brakujących danych. Metoda wykrywa również wyraźne poziome przesunięcia bez zmiany średniej jasności, porównując sąsiednie wiersze na granicach bloków. To heurystyki, które mogą nie wykryć wszystkich uszkodzeń. Korekta współczynników obsługuje wyłącznie określone sekwencyjne JPEG 8-bitowe, bez znaczników restartu; przy innych plikach stosowana jest tylko korekta pikseli, co jest zgłaszane w aplikacji i raporcie. Błędne kody Huffmana mogą wymagać przybliżonej interpretacji; aplikacja zgłasza ich liczbę, a wynik może zawierać dodatkowe artefakty.

To heurystyka, nie pełny odpowiednik JAR ani gwarancja bezstratnej naprawy: może nie znaleźć uszkodzenia albo błędnie zmienić poprawny fragment. Odbudowa nagłówka z referencją obsługuje wyłącznie określone sekwencyjne trójkanałowe JPEG 8-bitowe z jednym skanem, bez restartów, i wymaga zachowanego, zgodnego nagłówka skanu oraz znacznika końca. Aplikacja nie obsługuje RAW. Przesunięcia zawijają piksele na krawędzi pasa, a kolory mogą być niedokładne. Brakujących danych nie da się odtworzyć. Zapis JPEG ponownie kompresuje obraz stratnie (jakość 95, bez podpróbkowania kolorów); PNG pozwala uniknąć dodatkowej kompresji stratnej. Oglądaj wyniki i zachowaj oryginały. Wyniki nie zachowują metadanych oryginalnego zdjęcia.

Poprawne zdjęcie przedstawiające inną scenę nie pozwala odzyskać brakujących danych; najlepszym źródłem są nienaruszone kopie tego samego pliku.

## Testy

Po zainstalowaniu zależności uruchom w katalogu projektu:

```powershell
.\.venv\Scripts\python.exe -m unittest -q
```

Przy wąskiej zmianie można uruchomić tylko test dotyczący zmienianego zachowania, podając jego pełną nazwę, np.:

```powershell
.\.venv\Scripts\python.exe -m unittest test_app.BandInteractionTests.test_batch_form_validates_folders_and_processes_a_jpeg
```

Pełny zestaw warto uruchomić przed wydaniem oraz po większych zmianach obejmujących kilka obszarów.

Testy interfejsu wymagają dostępnego środowiska graficznego; gdy Tkinter nie może otworzyć okna, są pomijane.

## Publikacja w GitHub

Plik [`.gitignore`](.gitignore) wyklucza lokalne katalogi ze zdjęciami, pliki JPEG i PNG, raporty aplikacji oraz typowe pliki środowiska Pythona. Wyjątkiem są wskazane zrzuty interfejsu w `docs/screenshots`, w tym zrzuty przedstawiające prawdziwe zdjęcia. Reguły nie chronią przed ręcznym przesłaniem plików przez przeglądarkę ani nie usuwają plików już śledzonych przez Git. Przed publikacją zawsze sprawdź przygotowaną listę plików i upewnij się, że nadaje się do upublicznienia.

Jeśli katalog nie jest jeszcze repozytorium Git, możesz wykonać:

```powershell
git init
git add .
git status --short
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/TWOJ_LOGIN/NAZWA_REPOZYTORIUM.git
git push -u origin main
```

Zastąp adres adresem swojego pustego repozytorium. Inne obrazy są domyślnie ignorowane; dodaj je świadomie dopiero po sprawdzeniu praw i metadanych.

## Licencja

Copyright (c) 2026 mojestrony.pl. Projekt udostępniono na licencji [GNU AGPL w wersji 3](LICENSE), bez automatycznego wyboru późniejszych wersji. AGPL dopuszcza zastosowania komercyjne na swoich warunkach. Aby uzgodnić inne warunki, skontaktuj się z właścicielem praw: mojestrony.pl. Szczegóły: [osobna licencja komercyjna](LICENSE-COMMERCIAL.md). Zależności mają własne licencje.
