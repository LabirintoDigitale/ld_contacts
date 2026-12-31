# LD Contacts per Home Assistant

Integrazione per Home Assistant che tiene la rubrica dell'app NaviSIP (Android) in Home Assistant, nei due sensi.

## Installazione con HACS

1. In HACS → menu (⋮) → **Repository personalizzati**: aggiungi `https://github.com/LabirintoDigitale/ld_contacts`, categoria **Integrazione**.
2. Cerca «LD Contacts» in HACS e installala.
3. Riavvia Home Assistant.
4. Aggiungi a `configuration.yaml`:

   ```yaml
   ld_contacts:
   ```

5. Riavvia di nuovo Home Assistant.
6. Nell'app NaviSIP: Configurazione → Home Assistant → **Rubrica: spenta (tocca per attivare)**.

Installazione a mano: copia `custom_components/ld_contacts` in `/config/custom_components/`.

## Cosa si vede in Home Assistant

- Nella barra laterale compare **Contatti LD**: l'elenco dei contatti, con ricerca per nome, numero o email, e il dettaglio di quello selezionato.
- `sensor.ld_contacts`: numero di contatti. Gli attributi dicono quante modifiche sono partite da Home Assistant,
  quanti hanno la foto e quando è stata l'ultima sincronizzazione.
- **Lista nera**: seconda sezione del pannello con i numeri bloccati nell'app NaviSIP (data del blocco e, se il numero
  è in rubrica, il nome). La lista arriva intera dal telefono quando cambia (`POST /api/ld_contacts/blocked`).
- `sensor.ld_contacts_lista_nera`: quanti numeri bloccati; l'attributo `numeri` ha l'elenco (di tutti gli utenti, senza
  doppioni), utile in un'automazione o per passarlo al centralino.
- Le foto restano in `/config/ld_contacts/photos/<id>.jpg`, e si leggono solo con il token
  (`/api/ld_contacts/photo/<id>`).

## Backup delle impostazioni di NaviSIP

Dall'app: Configurazione → Sistema → **Backup e ripristino**. Il salvataggio e il ripristino sono sempre a mano.
I backup restano in `/config/ld_contacts/backups/<id utente>/`, gli ultimi 5 per utente. Sono cifrati sul telefono con
una password scelta nell'app: Home Assistant non la conosce, e senza password non si possono aprire.
Su un telefono nuovo basta scrivere indirizzo e token (dello stesso utente) e scegliere il backup da ripristinare.

## Più utenti

Ogni rubrica appartiene all'utente di Home Assistant con cui l'app sincronizza (il token): l'app non deve dichiarare il nome, lo capisce Home Assistant. Ogni utente vede nel pannello solo la propria rubrica, e le rubriche di utenti diversi restano separate anche con lo stesso id del telefono.

Il servizio `ld_contacts.update_contact` lavora sulla rubrica di chi lo chiama. Da un'automazione o uno script, aggiungi `user` con l'id utente.

## Modificare un contatto da Home Assistant

Si chiama il servizio con l'id del contatto (il numero che lo identifica nel telefono) e i campi da cambiare.
Ogni campo passato sostituisce quello di prima: le liste (come `phones`) vanno passate per intero.

```yaml
service: ld_contacts.update_contact
data:
  id: "42"
  data:
    name: "Mario Rossi"
    phones:
      - number: "+39 333 1234567"
        type: 2
        label: ""
```

Il tipo del numero segue Android: 1 casa, 2 cellulare, 3 lavoro (vedi `ContactsContract.CommonDataKinds.Phone`).

## Campi di un contatto

`name`, `given`, `family`, `prefix`, `middle`, `suffix`, `nickname`, `company`, `title`, `department`,
`notes`, `phones` (number, type, label), `emails` (address, type, label), `addresses` (formatted, street,
pobox, neighborhood, city, region, postcode, country, type, label), `websites` (url),
`events` (date, type, label), `im` (protocol, data, label), `relations` (name, type, label).

## Note

- È un trasferimento in chiaro sulla rete di casa, verso il tuo Home Assistant: non passa per servizi esterni.
- Le foto sono ridotte a 256 px in JPEG.
- La sincronizzazione parte quando la rubrica cambia (con un ritardo di qualche secondo) e ogni 10 minuti.
