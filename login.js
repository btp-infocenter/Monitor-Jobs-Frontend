// Guarda, borra y lee el pase de sesión en una cookie del navegador, y le avisa a la
// app cuál es. Streamlit llama a esta función cada vez que cambian los datos.
export default function (component) {
  const { data, parentElement, setStateValue } = component;
  const name = data.name;
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  const options = `; Path=/; SameSite=Lax${secure}`;

  if (data.clear) {
    document.cookie = `${name}=; Max-Age=0${options}`;
  } else if (data.set) {
    document.cookie = `${name}=${encodeURIComponent(data.set)}; Max-Age=${data.maxAge}${options}`;
  }

  const found = document.cookie.split("; ").find((entry) => entry.startsWith(`${name}=`));
  const token = found ? decodeURIComponent(found.slice(name.length + 1)) : "";
  // Solo se avisa cuando cambia, para no hacer trabajar a la app de más.
  if (parentElement.reportedToken !== token) {
    parentElement.reportedToken = token;
    setStateValue("token", token);
  }
}
