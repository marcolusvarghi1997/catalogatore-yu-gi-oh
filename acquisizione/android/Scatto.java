package it.catalogatore.fotocamera;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.ImageFormat;
import android.graphics.Rect;
import android.hardware.camera2.*;
import android.hardware.camera2.params.OutputConfiguration;
import android.hardware.camera2.params.SessionConfiguration;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.media.Image;
import android.media.ImageReader;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.util.Range;
import android.util.Size;
import android.view.Surface;
import android.view.WindowManager;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

public final class Scatto extends Activity {
    private static final float ZOOM = 2.0f;
    private static final long PAUSA_FLASH_MS = 1000;
    private static final long TOLLERANZA_FLASH_MS = 35;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private File destinazione;
    private CameraDevice camera;
    private CameraCharacteristics caratteristiche;
    private ImageReader lettore;
    private ImageReader anteprima;
    private CameraCaptureSession sessione;
    private CaptureRequest richiestaFoto;
    private CaptureRequest richiestaFlash;
    private int apertura;
    private int fotogrammi;
    private boolean richiesto;
    private boolean doppioScatto;
    private boolean normaleSalvata;
    private boolean flashConfermato;
    private ByteBuffer jpegFlash;
    private long inizioFotoNormale;
    private long attesaRichiestaFlash;
    private boolean permessoInCorso;
    private final Runnable scadenza = () -> errore("Tempo di scatto scaduto.");
    private final Runnable scattoForzato = this::scatta;
    private final Runnable scattoFlash = () -> acquisisci(richiestaFlash);

    @Override public void onCreate(Bundle stato) {
        super.onCreate(stato);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED);
        TextView testo = new TextView(this);
        testo.setText("Catalogatore Yu-Gi-Oh! · Fotocamera USB");
        setContentView(testo);
        attesaRichiestaFlash = getPreferences(MODE_PRIVATE).getLong("attesaFlash", PAUSA_FLASH_MS);
        riceviScatto(getIntent());
    }

    @Override protected void onNewIntent(Intent intento) {
        super.onNewIntent(intento);
        riceviScatto(intento);
    }

    private void riceviScatto(Intent intento) {
        String id = intento.getStringExtra("scatto");
        if (id == null || !id.matches("[0-9a-f]{32}")) {
            return;
        }
        File file = new File(getCacheDir(), id);
        if (destinazione != null) {
            if (!file.equals(destinazione)) {
                try {
                    scrivi(file, messaggioErrore("Scatto precedente ancora in corso."));
                } catch (IOException ignorata) { }
            }
            return;
        }
        destinazione = file;
        doppioScatto = intento.getBooleanExtra("flash", false);
        normaleSalvata = false;
        flashConfermato = false;
        jpegFlash = null;
        fotogrammi = 0;
        handler.postDelayed(scadenza, 12000);
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            if (sessione == null) {
                apriFotocamera();
            } else {
                handler.postDelayed(scattoForzato, 1600);
            }
        } else if (!permessoInCorso) {
            permessoInCorso = true;
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 1);
        }
    }

    @Override public void onRequestPermissionsResult(int richiesta, String[] permessi, int[] esiti) {
        super.onRequestPermissionsResult(richiesta, permessi, esiti);
        permessoInCorso = false;
        if (destinazione == null) return;
        if (esiti.length != 0 && esiti[0] == PackageManager.PERMISSION_GRANTED) {
            apriFotocamera();
        } else {
            errore("Concedi il permesso Fotocamera a Catalogatore Yu-Gi-Oh! sul telefono.");
        }
    }

    private void apriFotocamera() {
        int generazione = ++apertura;
        try {
            CameraManager manager = getSystemService(CameraManager.class);
            String posteriore = null;
            Size migliore = null;
            boolean massima = false;
            for (String nome : manager.getCameraIdList()) {
                CameraCharacteristics info = manager.getCameraCharacteristics(nome);
                if (!Integer.valueOf(CameraCharacteristics.LENS_FACING_BACK)
                        .equals(info.get(CameraCharacteristics.LENS_FACING))) {
                    continue;
                }
                StreamConfigurationMap mappa = info.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
                StreamConfigurationMap mappaMax = Build.VERSION.SDK_INT >= 31
                        ? info.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP_MAXIMUM_RESOLUTION) : null;
                Size normale = jpegMassimo(mappa);
                Size ultra = jpegMassimo(mappaMax);
                Size formato = pixel(ultra) > pixel(normale) ? ultra : normale;
                if (pixel(formato) > pixel(migliore)) {
                    posteriore = nome;
                    migliore = formato;
                    massima = formato == ultra;
                }
            }
            if (posteriore == null) {
                errore("Nessuna fotocamera posteriore con uscita JPEG.");
                return;
            }
            caratteristiche = manager.getCameraCharacteristics(posteriore);
            StreamConfigurationMap mappa = caratteristiche.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
            Size preview = null;
            for (Size formato : mappa.getOutputSizes(ImageFormat.YUV_420_888)) {
                if (preview == null || Math.abs(pixel(formato) - 307200) < Math.abs(pixel(preview) - 307200)) {
                    preview = formato;
                }
            }
            if (preview == null) {
                errore("Anteprima Camera2 assente.");
                return;
            }
            anteprima = ImageReader.newInstance(preview.getWidth(), preview.getHeight(), ImageFormat.YUV_420_888, 2);
            anteprima.setOnImageAvailableListener(sorgente -> {
                if (sorgente != anteprima) return;
                try (Image ignorata = sorgente.acquireLatestImage()) { }
            }, handler);
            lettore = ImageReader.newInstance(migliore.getWidth(), migliore.getHeight(), ImageFormat.JPEG, 1);
            lettore.setOnImageAvailableListener(sorgente -> {
                if (sorgente != lettore) return;
                try (Image foto = sorgente.acquireNextImage()) {
                    if (foto != null && richiesto) {
                        riceviJpeg(foto.getPlanes()[0].getBuffer());
                    }
                } catch (Exception e) {
                    errore(e.toString());
                }
            }, handler);
            boolean altaRisoluzione = massima;
            boolean autofocus = supportaAutofocus(caratteristiche.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES));
            manager.openCamera(posteriore, new CameraDevice.StateCallback() {
                @Override public void onOpened(CameraDevice dispositivo) {
                    if (generazione != apertura) {
                        dispositivo.close();
                        return;
                    }
                    camera = dispositivo;
                    configura(altaRisoluzione, autofocus, generazione);
                }
                @Override public void onDisconnected(CameraDevice dispositivo) {
                    dispositivo.close();
                    if (generazione == apertura) errore("Fotocamera scollegata.");
                }
                @Override public void onError(CameraDevice dispositivo, int codice) {
                    dispositivo.close();
                    if (generazione == apertura) errore("Errore Camera2 " + codice);
                }
            }, handler);
        } catch (Exception e) {
            errore(e.toString());
        }
    }

    private static long pixel(Size formato) {
        return formato == null ? 0 : (long) formato.getWidth() * formato.getHeight();
    }

    private static boolean supportaAutofocus(int[] modi) {
        if (modi != null) {
            for (int modo : modi) {
                if (modo == CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE) {
                    return true;
                }
            }
        }
        return false;
    }

    private static Size jpegMassimo(StreamConfigurationMap mappa) {
        if (mappa == null) {
            return null;
        }
        Size migliore = null;
        for (Size[] formati : Arrays.asList(mappa.getOutputSizes(ImageFormat.JPEG),
                mappa.getHighResolutionOutputSizes(ImageFormat.JPEG))) {
            if (formati != null) {
                for (Size formato : formati) {
                    if (pixel(formato) > pixel(migliore)) {
                        migliore = formato;
                    }
                }
            }
        }
        return migliore;
    }

    private void configura(boolean massima, boolean autofocus, int generazione) {
        Surface jpeg = lettore.getSurface();
        Surface video = anteprima.getSurface();
        CameraCaptureSession.StateCallback callback = new CameraCaptureSession.StateCallback() {
            @Override public void onConfigured(CameraCaptureSession pronta) {
                if (generazione != apertura) {
                    pronta.close();
                    return;
                }
                try {
                    sessione = pronta;
                    CaptureRequest.Builder richiesta = camera.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE);
                    richiesta.addTarget(jpeg);
                    imposta3A(richiesta, autofocus);
                    impostaZoom(richiesta, massima);
                    richiesta.set(CaptureRequest.JPEG_QUALITY, (byte) 100);
                    if (massima) {
                        richiesta.set(CaptureRequest.SENSOR_PIXEL_MODE, CaptureRequest.SENSOR_PIXEL_MODE_MAXIMUM_RESOLUTION);
                    }
                    richiestaFoto = richiesta.build();
                    if (Boolean.TRUE.equals(caratteristiche.get(CameraCharacteristics.FLASH_INFO_AVAILABLE))) {
                        richiesta.set(CaptureRequest.FLASH_MODE, CaptureRequest.FLASH_MODE_SINGLE);
                        richiestaFlash = richiesta.build();
                    }
                    CaptureRequest.Builder preview = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                    preview.addTarget(video);
                    imposta3A(preview, autofocus);
                    impostaZoom(preview, false);
                    sessione.setRepeatingRequest(preview.build(), new CameraCaptureSession.CaptureCallback() {
                        @Override public void onCaptureCompleted(CameraCaptureSession s, CaptureRequest r,
                                                                 TotalCaptureResult dati) {
                            if (s != sessione || destinazione == null || richiesto) return;
                            if (fotogrammi < 4 && ++fotogrammi < 4) return;
                            Integer af = dati.get(CaptureResult.CONTROL_AF_STATE);
                            Integer ae = dati.get(CaptureResult.CONTROL_AE_STATE);
                            boolean fuoco = !autofocus || af == null
                                    || af == CaptureResult.CONTROL_AF_STATE_PASSIVE_FOCUSED;
                            boolean luce = ae == null || ae == CaptureResult.CONTROL_AE_STATE_CONVERGED;
                            if (fuoco && luce) {
                                scatta();
                            }
                        }
                    }, handler);
                    // Anche con una scena scura, il telefono deve restituire lo scatto o un errore.
                    handler.postDelayed(scattoForzato, 1600);
                } catch (Exception e) {
                    errore(e.toString());
                }
            }

            @Override public void onConfigureFailed(CameraCaptureSession sessione) {
                if (generazione == apertura) errore("Configurazione Camera2 non riuscita.");
            }
        };
        try {
            if (massima) {
                OutputConfiguration foto = new OutputConfiguration(jpeg);
                foto.addSensorPixelModeUsed(CaptureRequest.SENSOR_PIXEL_MODE_MAXIMUM_RESOLUTION);
                camera.createCaptureSession(new SessionConfiguration(SessionConfiguration.SESSION_REGULAR,
                        Arrays.asList(new OutputConfiguration(video), foto), getMainExecutor(), callback));
            } else {
                camera.createCaptureSession(Arrays.asList(video, jpeg), callback, handler);
            }
        } catch (Exception e) {
            errore(e.toString());
        }
    }

    private static void imposta3A(CaptureRequest.Builder richiesta, boolean autofocus) {
        richiesta.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON);
        richiesta.set(CaptureRequest.FLASH_MODE, CaptureRequest.FLASH_MODE_OFF);
        if (autofocus) {
            richiesta.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE);
        }
    }

    private void impostaZoom(CaptureRequest.Builder richiesta, boolean massima) {
        if (Build.VERSION.SDK_INT >= 30) {
            Range<Float> rapporti = caratteristiche.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE);
            if (rapporti != null && rapporti.contains(ZOOM)) {
                richiesta.set(CaptureRequest.CONTROL_ZOOM_RATIO, ZOOM);
                return;
            }
        }
        Float limite = caratteristiche.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM);
        if (limite == null || limite < ZOOM) {
            throw new IllegalStateException("La fotocamera posteriore non supporta lo zoom 2×.");
        }
        boolean senzaCorrezione = Build.VERSION.SDK_INT >= 28 && Integer.valueOf(CaptureRequest.DISTORTION_CORRECTION_MODE_OFF)
                .equals(richiesta.get(CaptureRequest.DISTORTION_CORRECTION_MODE));
        Rect sensore = caratteristiche.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE);
        if (Build.VERSION.SDK_INT >= 31 && massima) {
            sensore = caratteristiche.get(senzaCorrezione
                    ? CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE_MAXIMUM_RESOLUTION
                    : CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE_MAXIMUM_RESOLUTION);
        } else if (senzaCorrezione) {
            sensore = caratteristiche.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE);
        }
        if (sensore == null) {
            throw new IllegalStateException("Area del sensore non disponibile per lo zoom 2×.");
        }
        int larghezza = (int) (sensore.width() / ZOOM);
        int altezza = (int) (sensore.height() / ZOOM);
        int sinistra = (sensore.width() - larghezza) / 2;
        int alto = (sensore.height() - altezza) / 2;
        richiesta.set(CaptureRequest.SCALER_CROP_REGION, new Rect(sinistra, alto, sinistra + larghezza, alto + altezza));
    }

    private void scatta() {
        if (destinazione == null || richiesto || sessione == null) {
            return;
        }
        if (doppioScatto && richiestaFlash == null) {
            errore("Flash non disponibile sulla fotocamera posteriore selezionata.");
            return;
        }
        richiesto = true;
        acquisisci(richiestaFoto);
    }

    private void acquisisci(CaptureRequest richiesta) {
        try {
            sessione.capture(richiesta, new CameraCaptureSession.CaptureCallback() {
                @Override public void onCaptureStarted(CameraCaptureSession s, CaptureRequest r,
                                                       long istante, long numero) {
                    if (s != sessione || !doppioScatto) return;
                    if (r == richiestaFoto) {
                        inizioFotoNormale = istante;
                        handler.postDelayed(scattoFlash, attesaRichiestaFlash);
                    } else {
                        long intervallo = (istante - inizioFotoNormale) / 1000000;
                        Log.i("CatalogatoreUSB", "Intervallo esposizioni 60°: " + intervallo + " ms");
                        // Il driver introduce una latenza tra la richiesta del flash e l’esposizione.
                        long correzione = PAUSA_FLASH_MS - intervallo;
                        if (Math.abs(correzione) > TOLLERANZA_FLASH_MS) {
                            attesaRichiestaFlash = Math.max(0, Math.min(PAUSA_FLASH_MS, attesaRichiestaFlash + correzione));
                            getPreferences(MODE_PRIVATE).edit().putLong("attesaFlash", attesaRichiestaFlash).apply();
                        }
                    }
                }

                @Override public void onCaptureCompleted(CameraCaptureSession s, CaptureRequest r,
                                                         TotalCaptureResult dati) {
                    if (s != sessione || r != richiestaFlash) return;
                    Integer stato = dati.get(CaptureResult.FLASH_STATE);
                    if (!Integer.valueOf(CaptureResult.FLASH_STATE_FIRED).equals(stato)) {
                        errore("Camera2 non ha confermato lo scatto con flash (stato " + stato + ").");
                        return;
                    }
                    flashConfermato = true;
                    try {
                        completaFlash();
                    } catch (IOException e) {
                        errore(e.toString());
                    }
                }

                @Override public void onCaptureFailed(CameraCaptureSession s, CaptureRequest r, CaptureFailure errore) {
                    if (s == sessione) errore("Scatto Camera2 fallito (" + errore.getReason() + ").");
                }
            }, handler);
        } catch (Exception e) {
            errore(e.toString());
        }
    }

    private void riceviJpeg(ByteBuffer dati) throws IOException {
        if (!doppioScatto || !normaleSalvata) {
            scrivi(destinazione, dati);
            normaleSalvata = true;
            if (!doppioScatto) completa();
        } else if (flashConfermato) {
            scrivi(destinazioneFlash(), dati);
            completa();
        } else {
            jpegFlash = ByteBuffer.allocate(dati.remaining());
            jpegFlash.put(dati).flip();
        }
    }

    private File destinazioneFlash() {
        return new File(destinazione.getPath() + ".flash");
    }

    private void completaFlash() throws IOException {
        if (jpegFlash == null) return;
        scrivi(destinazioneFlash(), jpegFlash);
        completa();
    }

    private void completa() {
        destinazione = null;
        richiesto = false;
        jpegFlash = null;
        handler.removeCallbacks(scadenza);
        handler.removeCallbacks(scattoForzato);
    }

    private static void scrivi(File destinazione, ByteBuffer dati) throws IOException {
        File parziale = new File(destinazione.getPath() + ".tmp");
        try (FileOutputStream uscita = new FileOutputStream(parziale)) {
            while (dati.hasRemaining()) {
                uscita.getChannel().write(dati);
            }
        }
        if (!parziale.renameTo(destinazione)) {
            throw new IOException("Impossibile rendere disponibile lo scatto via USB.");
        }
    }

    private static ByteBuffer messaggioErrore(String messaggio) {
        return ByteBuffer.wrap(("ERRORE: " + messaggio).getBytes(StandardCharsets.UTF_8));
    }

    private void errore(String messaggio) {
        try {
            if (destinazione != null) {
                scrivi(normaleSalvata ? destinazioneFlash() : destinazione, messaggioErrore(messaggio));
            }
        } catch (IOException e) {
            Log.w("CatalogatoreUSB", messaggio, e);
        }
        completa();
        chiudiFotocamera();
    }

    private void chiudiFotocamera() {
        apertura++;
        richiesto = false;
        handler.removeCallbacks(scadenza);
        handler.removeCallbacks(scattoForzato);
        handler.removeCallbacks(scattoFlash);
        if (sessione != null) sessione.close();
        if (camera != null) camera.close();
        if (lettore != null) lettore.close();
        if (anteprima != null) anteprima.close();
        sessione = null;
        camera = null;
        lettore = null;
        anteprima = null;
        richiestaFoto = null;
        richiestaFlash = null;
    }

    @Override protected void onStop() {
        errore("La fotocamera USB è uscita dal primo piano.");
        super.onStop();
    }
}
