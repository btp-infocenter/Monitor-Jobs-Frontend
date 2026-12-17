// Tabla de jobs con aspecto de tabla Fiori (sap.m.Table). Streamlit llama a esta
// función cada vez que cambian los datos. Todo el texto de SAP se escribe con
// textContent, nunca como HTML.
export default function (component) {
  const { data, parentElement, setStateValue } = component;
  const root = parentElement.querySelector(".fiori-table");
  // El orden elegido en las cabeceras se conserva entre actualizaciones.
  const view = root.fioriView || (root.fioriView = { column: null, descending: false });
  const columns = data.columns;
  const selected = data.selected;

  const element = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const sortValue = (row, column) => (row.sort && column in row.sort ? row.sort[column] : row[column]);
  const sortedRows = () => {
    if (!view.column) return data.rows;
    const direction = view.descending ? -1 : 1;
    return [...data.rows].sort((a, b) => {
      const left = sortValue(a, view.column);
      const right = sortValue(b, view.column);
      // Los valores vacíos van siempre al final.
      if (left === null || left === undefined) return right === null || right === undefined ? 0 : 1;
      if (right === null || right === undefined) return -1;
      if (typeof left === "number" && typeof right === "number") return (left - right) * direction;
      return String(left).localeCompare(String(right), "es", { numeric: true }) * direction;
    });
  };

  const select = (key) => setStateValue("selected", key === selected ? null : key);

  const render = () => {
    const table = element("table");
    const head = table.createTHead().insertRow();
    for (const column of columns) {
      const cell = element("th", column.align === "end" ? "end" : "");
      cell.scope = "col";
      const button = element("button", "", column.label);
      button.type = "button";
      if (view.column === column.id) {
        cell.setAttribute("aria-sort", view.descending ? "descending" : "ascending");
        button.append(element("span", "sort", view.descending ? "▼" : "▲"));
      }
      button.onclick = () => {
        view.descending = view.column === column.id ? !view.descending : false;
        view.column = column.id;
        render();
      };
      cell.append(button);
      head.append(cell);
    }
    head.append(element("th", "navigation"));

    const body = table.createTBody();
    for (const row of sortedRows()) {
      const line = body.insertRow();
      line.tabIndex = 0;
      if (row.key === selected) {
        line.className = "selected";
        line.setAttribute("aria-selected", "true");
      }
      line.onclick = () => select(row.key);
      line.onkeydown = (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          select(row.key);
        }
      };
      for (const column of columns) {
        const cell = line.insertCell();
        if (column.align === "end") cell.className = "end";
        if (column.id === "name") {
          // Identificador de objeto: nombre en negrita y número de job debajo.
          cell.append(element("span", "title", row.name), element("span", "subtitle", row.count));
          continue;
        }
        const text = element("span", "", row[column.id]);
        const color = row.colors && row.colors[column.id];
        if (color) {
          text.className = "status";
          text.style.color = color;
        }
        cell.append(text);
      }
      line.insertCell().className = "navigation";
    }
    root.replaceChildren(table);
  };

  render();
}
