# Jądra obliczeniowe

Plik `render.hpp` udostępnia funkcję `hiphpclib::render_pixel(settings, x, y)`. Oba algorytmy współdzielą kamerę perspektywiczną, geometrię i generator próbek. Trzy wbudowane sceny mają pionowy kąt widzenia 45°. Dla sceny z pliku kąt widzenia ustalasz w konfiguracji kamery. Współrzędne liczymy od lewego górnego rogu całego obrazu również wtedy, gdy urządzenie renderuje tylko fragment.

## Co mierzymy

| Algorytm | Wynik pojedynczej próbki | Parametry wpływające na dokładność |
| --- | --- | --- |
| `ao` (0) | 1 dla odsłoniętego kierunku, 0 dla przeszkody w promieniu 2,5 jednostki. Tło ma wartość 1. | Liczba próbek na piksel |
| `path` (1) | Suma emisji powierzchni i radiancji otoczenia. Każdy wkład jest ważony iloczynem albedo poprzednich odbić. | Liczba próbek na piksel oraz maksymalna liczba odbić |

Każda próbka losuje położenie w obrębie piksela. Kierunki wtórne mają gęstość równą cosinusowi kąta z normalną podzielonemu przez π. Dla materiału lambertowskiego po uwzględnieniu tej gęstości waga odbicia jest równa albedo. Wartość `depth = 1` obejmuje światło docierające z nieba po jednym odbiciu. Większe wartości dopuszczają także światło pośrednie. Na ostatniej powierzchni uwzględniamy jej własną emisję. W AO pomijamy `depth` oraz parametry materiału.

Wynik stanowi średnia liniowych wartości RGB typu `float`. AO zapisuje tę samą wartość do trzech kanałów. Błędy należy mierzyć przed korekcją gamma, zaokrągleniem i zapisem podglądu. AO oraz path tracing opisują różne wielkości fizyczne, dlatego każdy z nich wymaga osobnego obrazu odniesienia.

## Sceny

| Identyfikator | Geometria | Cel eksperymentu |
| --- | --- | --- |
| `open` (0) | Trzy kule i otwarta przestrzeń | Sprawdzenie narzutu wykonania i kosztu krótkich ścieżek |
| `cluster` (1) | 25 kul o różnych promieniach w pięciu przesuniętych rzędach | Wpływ kosztu testów przecięcia i zróżnicowanego zasłonięcia |
| `corridor` (2) | Trzy kule i trzy ściany, otwarty dach i wejście | Wpływ liczby odbić i pośredniego oświetlenia barwnych ścian |

Wbudowane sceny definiuje `scenes.hpp`. Każda zawiera płaszczyznę podłoża, a test przecięcia sprawdza prymitywy liniowo. Po zmianie geometrii, kamery, materiału lub oświetlenia oblicz nowy obraz odniesienia.

## Sceny z plików

Koordynator odczytuje opis sceny TOML oraz geometrię OBJ i wysyła jej dane do urządzeń. Podczas przygotowania zadania identyfikator 3 oznacza scenę z własną kamerą, kolorami nieba, opcjonalnym podłożem, kulami i trójkątami. Dopuszczamy po 100 000 obiektów obu typów. Podłoże leży w płaszczyźnie `y = 0` i jest widoczne od góry. Dla kamery patrzącej w stronę ujemnej osi Z z osią Y skierowaną w górę dodatnia oś X biegnie w prawo. Kolor nieba poniżej horyzontu jest równy kolorowi horyzontu.

W pliku `scene_input.hpp` proces roboczy odtwarza parametry kamery i geometrię. Następnie kod w `bvh.hpp` buduje na CPU hierarchię brył ograniczających (BVH). Podział przebiega przez medianę środków obiektów wzdłuż najdłuższej osi. Liść zawiera do czterech obiektów. Węzły zajmują ciągłą tablicę. Pole `escape` umożliwia przejście za całe pominięte poddrzewo bez stosu i rekurencji w jądrze obliczeniowym. Wariant GPU kopiuje węzły i obiekty do pamięci urządzenia przed renderowaniem. Przygotowanie BVH i przesłanie geometrii odbywają się poza pomiarem czasu renderowania.

W `custom_scene.hpp` trójkąty mają płaskie normalne geometryczne. Obie strony powierzchni mogą emitować i rozpraszać światło. Albedo ma wartości od 0 do 1. Emisja i światło otoczenia mogą przekraczać 1. Path tracer losuje kierunki zgodnie z rozkładem cosinusowym. Nie wybiera bezpośrednio punktów na źródłach światła, więc małe emitery mogą dawać duży szum nawet przy wielu próbkach na piksel.

## Powtarzalność i kontrola błędu

Generator w `sampling.hpp` wykorzystuje 32-bitową funkcję mieszającą PCG RXS-M-XS. Klucz zależy od ziarna oraz globalnych współrzędnych piksela. Każda ścieżka rozpoczyna losowanie od własnego licznika wyznaczonego przez indeks próbki. Skrócenie jednej ścieżki nie zmienia próbek następnych ścieżek.

Przy tym samym ziarnie pierwsze 16 próbek przebiegu z 64 próbkami odpowiada przebiegowi z 16 próbkami. Dzięki temu łatwiej porównać warianty, ale ich błędy są skorelowane. Zastosuj osobne ziarna dla referencji i walidacji. Powtórzenie z jednym ziarnem sprawdza stabilność czasu. Rozrzut błędu Monte Carlo wymaga wielu ziaren.

Przed właściwym pomiarem sprawdź różnicę między dwiema niezależnymi referencjami na tych samych scenach. Dla `path` osobno zwiększ głębokość, ponieważ sam wzrost liczby próbek nie usuwa błędu obcięcia ścieżek. Wartości referencyjne również są przybliżeniem.

Powierzchnie są nieprzezroczyste. Promień wtórny startuje w odległości 0,0001 jednostki od powierzchni, a odległość graniczna wynosi 10 000. Po zmianie skali świata te stałe wymagają weryfikacji. Przy porównywaniu CPU i GPU należy uwzględnić różnice zaokrągleń, funkcji trygonometrycznych i klasyfikacji promieni stycznych do powierzchni.

## Testy

Plik `tests.cpp` można skompilować osobno w C++17. Testy obejmują przecięcia, rozkład kierunków, zgodność początkowych próbek, powtarzalność, wpływ ziarna, zakres RGB i wkład światła pośredniego. Dla scen własnych sprawdzają też działanie kamery, emisję HDR, walidację danych oraz zgodność BVH z liniowym przeglądem geometrii dla 2048 promieni.
