# Własne zadanie w C++, HIP i CUDA

Moduł `hiphpclib.native` kompiluje pojedynczy plik źródłowy C++17 do osobnego programu. Do uruchomienia wersji CPU wystarczy kompilator zgodny z GCC. Przygotowanie kodu GPU wymaga odpowiedniego zestawu narzędzi.

| Parametr `backend` | Kompilator | Przeznaczenie |
| --- | --- | --- |
| `cpu` | `g++` lub program wskazany przez `CXX` | Kod C++ |
| `amd` | `hipcc` z `HIP_PLATFORM=amd` | HIP na AMD |
| `nvidia` | `hipcc` z `HIP_PLATFORM=nvidia` | HIP na NVIDIA |
| `cuda` | `nvcc` | Natywny kod CUDA na NVIDIA |

## Sprawdzenie urządzeń i obliczeń

Przykład [AXPY](../examples/axpy.cpp) oblicza `y[i] = alpha * x[i] + y[i]` dla 131 071 elementów. Taka długość pozwala sprawdzić także ostatni, niepełny blok GPU. Wynik jest porównywany element po elemencie z obliczeniem w podwójnej precyzji. Liczby w przykładzie są dobrane tak, aby można je było reprezentować dokładnie. Dla dowolnych danych zmiennoprzecinkowych należy dobrać tolerancję do badanego algorytmu.

Po instalacji pakietu uruchom poniższe polecenia w głównym katalogu repozytorium. Wybierz warianty pasujące do dostępnych urządzeń.

```bash
python -m examples.axpy --backend cpu
python -m examples.axpy --backend amd --list
python -m examples.axpy --backend amd --device 0
python -m examples.axpy --backend nvidia --device 0
python -m examples.axpy --backend cuda --device 0
```

Skrypt kompiluje program w katalogu tymczasowym i usuwa go po zakończeniu. Argument `--arch` jest opcjonalny. Użyj architektury zgodnej z własną kartą i narzędziami, np. `--arch gfx1100` dla odpowiedniej karty AMD lub `--arch sm_86` dla odpowiedniej karty NVIDIA.

## Kompilacja z własnego programu

```python
import os
import subprocess
from pathlib import Path

from hiphpclib.native import compile_backend

target = Path("build/axpy.exe" if os.name == "nt" else "build/axpy")
command = compile_backend(Path("examples/axpy.cpp"), target, "cpu")
subprocess.run([str(target), "0"], check=True)
```

Funkcja `compile_backend` tworzy katalog docelowy, ustawia platformę HIP w środowisku kompilatora i zwraca listę argumentów polecenia. Funkcja `build_command` przyjmuje te same argumenty i tylko konstruuje listę. Przy ręcznym uruchamianiu `hipcc` ustaw także `HIP_PLATFORM`. Flagi wyłączają kontrakcję mnożenia i dodawania tam, gdzie obsługuje ją dany kompilator. Zgodność wyników między architekturami trzeba sprawdzić eksperymentalnie.

Do budowania z poziomu własnego systemu kompilacji pobierz ścieżkę nagłówków poleceniem `python -c "from hiphpclib.native import include_dir; print(include_dir())"`. Dodaj ją do listy ścieżek dołączania i użyj `#include <hiphpclib/runtime.hpp>`. Przy bezpośrednim użyciu `nvcc` zdefiniuj makro `HIPHPCLIB_CUDA`. Implementacja HIP używa nagłówków ROCm lub HIP dla NVIDIA.

W przestrzeni `hiphpclib::runtime` funkcja `list_devices()` zwraca indeks, nazwę, adres PCI i limit wątków na blok. Wybierz urządzenie przed alokacją buforów i zachowaj bieżące urządzenie do zwolnienia zasobów. Obiekt `DeviceBuffer<T>` zarządza pamięcią dla elementów kopiowalnych bajtowo. Powiększenie bufora przez `reserve` odrzuca jego dotychczasową zawartość. Metoda `upload` kopiuje elementy wektora na GPU, a `download` pobiera tyle elementów, ile mieści bieżący rozmiar wektora docelowego. Po uruchomieniu jądra sprawdź status przez `check(last_error(), "kernel launch")`.

## Eksperymenty rozproszone

Na każdym węźle przygotuj program dla lokalnego urządzenia przed serią pomiarów. Na wspólnym dysku używaj różnych nazw plików dla różnych platform i architektur. Przy wielu rangach na jednym węźle kontroluj ich przypisanie do urządzeń. Indeks 0 jest lokalny dla danego procesu i jego widocznych urządzeń.

W pomiarach zapisz polecenie kompilacji, platformę HIP, wersję kompilatora i identyfikator GPU. Pomiar całego skryptu przykładowego obejmuje kompilację i inicjalizację urządzenia. Do badania samego jądra użyj programu, który powtarza obliczenia bez ponownego uruchamiania procesu. Zsynchronizuj urządzenie przed zatrzymaniem zegara procesora.
