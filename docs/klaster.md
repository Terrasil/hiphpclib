# Uruchamianie na wielu węzłach

Zainstaluj na każdym hoście ten sam pakiet, kod aplikacji i zgodne implementacje MPI oraz mpi4py. Proces o randze 0 wywołuje funkcję koordynującą. Pozostałe rangi obsługują polecenia. Proste zadania przydzielisz przez [map_tasks](zadania.md). Przy dwóch komputerach wstaw po jednym adresie hosta w każdym wierszu pliku `hosts` i wykonaj w środowisku Open MPI z dostępem SSH oraz wspólnym katalogiem projektu.

```bash
mpiexec -n 2 --hostfile hosts --map-by ppr:1:node --wdir "$PWD" python -m examples.tasks --mpi
```

## Rozszerzenie protokołu

Zapisz poniższy kod jako `inventory.py` i wykonaj `mpiexec -n 2 python inventory.py`. Operacja lokalna jest rejestrowana na wszystkich rangach w czasie inicjalizacji. Obiekty MPI znajdują się w `session.comm`.

```python
import platform

from hiphpclib.mpi import MpiSession, launch


class Session(MpiSession):
    def __init__(self, comm, mpi):
        super().__init__(comm, mpi)
        self.register("platform", platform.platform)


def collect(session):
    for rank, system in enumerate(session.request("platform")):
        print(rank, session.hosts[rank], system)


if __name__ == "__main__":
    raise SystemExit(launch(collect, session_type=Session))
```

Używaj zaufanego środowiska i serializowalnych argumentów oraz wyników. Rejestruj identyczne nazwy na wszystkich rangach. Komendy `stop` i `tasks` są zarezerwowane. Nadpisz `close`, jeśli aplikacja musi zwolnić własne zasoby. Operacje zbiorowe wewnątrz własnej komendy muszą mieć identyczną kolejność na wszystkich rangach. Przed przejściem do takiej operacji uzgodnij między rangami powodzenie etapów lokalnych, żeby wyjątek jednego procesu nie zablokował pozostałych.
