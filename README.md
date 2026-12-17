# HIPHPCLib

**HIP High-Performance Computing Library**

HIPHPCLib to biblioteka Pythona do rozdzielania zadań, pomiaru czasu i energii oraz optymalizacji wielokryterialnej na systemach z CPU i GPU. Zawiera też nagłówek C++17 ułatwiający współdzielenie kodu między HIP i CUDA. Nazwa HIP oznacza [Heterogeneous-compute Interface for Portability](https://rocm.blogs.amd.com/software-tools-optimization/hipify/README.html).

## Instalacja i pierwszy przykład

Do pracy lokalnej wystarczy Python 3.11 lub nowszy. W głównym katalogu biblioteki uruchom poniższe polecenie w aktywnym środowisku Pythona.

```bash
python -m pip install .
```

Własny projekt może teraz importować pakiet z dowolnego katalogu. Podczas pracy nad źródłami możesz zamiast tego zainstalować pakiet edytowalny poleceniem `python -m pip install -e .`.

```python
from math import sqrt

from hiphpclib import map_tasks

if __name__ == "__main__":
    results = map_tasks(sqrt, [4, 9, 16, 25], workers=2)
    print(results)
```

## Co zawiera biblioteka

| Interfejs | Zastosowanie |
| --- | --- |
| [map_tasks](docs/zadania.md) | Niezależne zadania, procesy lokalne i podział według wag rang MPI. Wyniki w kolejności danych. |
| [optimize](docs/optymalizacja.md) | Pomiar powtórzeń, rozgrzewka, mediany, ograniczenia i front Pareto dla dowolnych funkcji. |
| `Device`, `Plan`, `partition`, `weights` | Opis urządzeń, proporcje na podstawie czasów wykonania oraz deterministyczny podział indeksów. |
| [create_meter, discover](docs/energia.md) | Odczyt liczników energii CPU, GPU lub zewnętrznego miernika. |
| [MpiSession, launch](docs/klaster.md) | Koordynator, lokalne operacje rang i protokół poleceń rozszerzany w aplikacji. |
| [compile_backend, include_dir](docs/native.md) | Kompilacja zewnętrznych programów C++17 i kodu GPU oraz wspólny nagłówek HIP i CUDA. |

## Przykłady

Polecenia uruchom z tego repozytorium po instalacji.

```bash
python -m examples.tasks --workers 2
python -m examples.optimize
python -m examples.axpy --backend cpu
```

Do AXPY potrzebny jest kompilator. Dla GPU wybierz odpowiedni SDK oraz `--backend amd`, `--backend cuda` albo `--backend nvidia`. Kod wykonywany na GPU dostarcza aplikacja. Samo przekazanie funkcji Pythona do `map_tasks` nie kompiluje jej do kodu urządzenia.

## MPI

Po przygotowaniu środowiska MPI zainstaluj opcjonalną zależność. Przykład dla Open MPI uruchamia dwie rangi i przydziela drugiej trzy razy większą część zadań.

```bash
python -m pip install ".[mpi]"
mpiexec -n 2 --bind-to none python -m examples.tasks --mpi --weights 1 3
mpiexec -n 2 --bind-to none python -m examples.optimize --mpi
```

## Testy

```bash
python -m unittest discover -s tests -v
python tests/mpi_tasks.py
```

Druga komenda wymaga trzech dostępnych miejsc dla procesów MPI. Na pojedynczym hoście z Open MPI możesz ustawić `MPIEXEC_FLAGS="--bind-to none --oversubscribe"` do testów poprawności.
