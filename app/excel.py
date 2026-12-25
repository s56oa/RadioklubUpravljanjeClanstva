"""Varen zapis vrstic v izvozne datoteke .xlsx."""
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell


def _varna_vrednost(ws, vrednost):
    if not isinstance(vrednost, str):
        return vrednost
    vrednost = ILLEGAL_CHARACTERS_RE.sub("", vrednost)
    if not vrednost.startswith("="):
        return vrednost
    celica = Cell(ws, row=1, column=1, value=vrednost)  # položaj določi ws.append
    celica.data_type = "s"
    return celica


def dodaj_vrstico(ws, vrednosti) -> None:
    """Doda vrstico; besedilo ostane besedilo tudi, če se začne z '=' (ne postane formula).

    Kontrolne znake, ki jih .xlsx ne dovoljuje, odstrani – sicer bi en sam vnos onemogočil izvoz.
    """
    ws.append([_varna_vrednost(ws, v) for v in vrednosti])
