def obtener_tipo_inventario_activo():
    tipo_param = request.args.get('tipo', '').strip().lower()
    if tipo_param in ['juguetes', 'bodega', 'tienda']:
        return tipo_param
    # Si viene en el form (POST)
    tipo_form = request.form.get('tipo_inventario', '').strip().lower()
    if tipo_form in ['juguetes', 'bodega', 'tienda']:
        return tipo_form
    return 'bodega' if current_user.rol == 'bodega' else 'tienda'
# pyright: reportCallIssue=false
import os
from werkzeug.utils import secure_filename
from flask import current_app, Blueprint, render_template, request, redirect, url_for, flash, abort, send_file, jsonify
from flask_login import login_required, current_user
from models import db, Product, StockAdjustment, ProductVariant
from decorators import admin_required, admin_or_bodega_required
import pandas as pd
from io import BytesIO

from datetime import datetime, timedelta
from routes.servidor import obtener_hora_bogota

inventory_bp = Blueprint('inventory_bp', __name__)

def limpiar_numero_int(val, default=0):
    if val is None:
        return default
    if isinstance(val, int):
        return val
    s = str(val).strip().replace('$', '').replace(' ', '').replace('.', '').replace(',', '')
    if not s:
        return default
    try:
        return int(float(s))
    except Exception:
        return default

def limpiar_numero_float(val, default=0.0):
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace('$', '').replace(' ', '')
    if not s:
        return default
    if '.' in s and ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif '.' in s:
        partes = s.split('.')
        if len(partes[-1]) == 3:
            s = s.replace('.', '')
    elif ',' in s:
        partes = s.split(',')
        if len(partes[-1]) == 3:
            s = s.replace(',', '')
        else:
            s = s.replace(',', '.')
    try:
        return float(s)
    except Exception:
        return default

@inventory_bp.route('/', methods=['GET'])
@login_required
@admin_or_bodega_required
def index():
    from models import Sale
    from sqlalchemy.sql import func as sql_func
    tipo = obtener_tipo_inventario_activo()
    q = request.args.get('q', '').strip()

    # Límite de 2 días (48 horas) para productos agregados recientemente
    try:
        ahora = obtener_hora_bogota()
    except Exception:
        ahora = datetime.now()
    limite_reciente = ahora - timedelta(days=2)

    # Consultar todos los productos activos del inventario
    todos = Product.query.filter_by(tipo_inventario=tipo, activo=True).all()

    # Ordenamiento Inteligente:
    # 1. Nuevos productos agregados en los últimos 2 días al inicio (el más nuevo primero)
    # 2. Los demás productos organizados alfabéticamente por nombre
    recientes = [p for p in todos if p.fecha_creacion and p.fecha_creacion >= limite_reciente]
    recientes.sort(key=lambda x: x.fecha_creacion, reverse=True)

    antiguos = [p for p in todos if not p.fecha_creacion or p.fecha_creacion < limite_reciente]
    antiguos.sort(key=lambda x: (x.nombre or '').lower())

    productos_ordenados = recientes + antiguos

    # Si se recibe búsqueda por query param
    if q:
        q_norm = q.lower()
        productos = []
        for p in productos_ordenados:
            match_sku = q_norm in (p.sku or '').lower()
            match_nombre = q_norm in (p.nombre or '').lower()
            match_var = any(q_norm in (v.nombre_variante or '').lower() for v in (p.variantes or []))
            if match_sku or match_nombre or match_var:
                productos.append(p)
    else:
        productos = productos_ordenados

    # --- KPIs: Valor total a costo, sugerido y total de unidades físicas ---
    valor_costo = 0.0
    valor_sugerido = 0.0
    total_stock_unidades = 0
    for p in todos:
        total_stock_unidades += p.total_stock
        if p.variantes:
            for v in p.variantes:
                costo = float(v.precio_costo or p.precio_costo or 0)
                sugerido = float(v.precio_sugerido or p.precio_sugerido or 0)
                valor_costo += costo * v.cantidad_stock
                valor_sugerido += sugerido * v.cantidad_stock
        else:
            valor_costo += float(p.precio_costo or 0) * p.cantidad_stock
            valor_sugerido += float(p.precio_sugerido or 0) * p.cantidad_stock

    # --- KPI: Total de ventas registradas ---
    total_ventas = float(db.session.query(sql_func.sum(Sale.monto_total)).scalar() or 0)

    return render_template(
        'inventory/index.html',
        productos=productos,
        limite_reciente=limite_reciente,
        busqueda_actual=q,
        valor_costo=valor_costo,
        valor_sugerido=valor_sugerido,
        total_ventas=total_ventas,
        total_productos=len(todos),
        total_stock_unidades=total_stock_unidades,
        tipo_activo=tipo
    )

@inventory_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
@admin_or_bodega_required
def nuevo():
    if request.method == 'POST':
        sku = (request.form.get('sku') or '').strip().upper()
        nombre = (request.form.get('nombre') or '').strip()

        if not sku or not nombre:
            flash('El SKU y el Nombre del producto son obligatorios.', 'danger')
            return render_template('inventory/form.html')

        # Verificar si el SKU ya existe para evitar fallas silenciosas en la BD
        existente = Product.query.filter_by(sku=sku).first()
        if existente:
            flash(f'Ya existe un producto con el código SKU "{sku}" ({existente.nombre}). Por favor utiliza otro código.', 'danger')
            return render_template('inventory/form.html')

        # --- Manejo de Imagen con verificación de directorio ---
        imagen_filename = None
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                upload_folder = current_app.config.get('UPLOAD_FOLDER', 'static/uploads')
                os.makedirs(upload_folder, exist_ok=True)
                filename = secure_filename(file.filename)
                file.save(os.path.join(upload_folder, filename))
                imagen_filename = filename

        # Sanitización de números compatible con teclados móviles y símbolos
        cantidad_stock = limpiar_numero_int(request.form.get('cantidad_stock'), default=0)
        precio_costo = limpiar_numero_float(request.form.get('precio_costo'), default=0.0)
        precio_minimo = limpiar_numero_float(request.form.get('precio_minimo'), default=0.0)
        precio_sugerido = limpiar_numero_float(request.form.get('precio_sugerido'), default=0.0)

        tipo = obtener_tipo_inventario_activo()
        nuevo_prod = Product(
            sku=sku,
            nombre=nombre,
            tipo_inventario=tipo,
            cantidad_stock=cantidad_stock,
            precio_costo=precio_costo,
            precio_minimo=precio_minimo,
            precio_sugerido=precio_sugerido,
            imagen=imagen_filename,
            observacion=request.form.get('observacion')
        )
        try:
            db.session.add(nuevo_prod)
            db.session.commit()
            
            # Crear ajuste inicial automáticamente en el Kardex
            ajuste_inicial = StockAdjustment(
                product_id=nuevo_prod.id,
                admin_id=current_user.id,
                tipo_movimiento='Creación Inicial',
                stock_anterior=0,
                stock_nuevo=nuevo_prod.cantidad_stock
            )
            db.session.add(ajuste_inicial)
            db.session.commit()

            flash(f'Producto «{nuevo_prod.nombre}» creado exitosamente.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error al crear producto: {e}")
            flash('Error al intentar guardar el producto en la base de datos.', 'danger')
            
    return render_template('inventory/form.html')

@inventory_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
@admin_or_bodega_required
def editar_producto(id):
    producto = Product.query.get_or_404(id)
    tipo = obtener_tipo_inventario_activo()
    if producto.tipo_inventario != tipo:
        abort(403)
    
    if request.method == 'POST':
        sku = (request.form.get('sku') or '').strip().upper()
        nombre = (request.form.get('nombre') or '').strip()

        if not sku or not nombre:
            flash('El SKU y el Nombre del producto son obligatorios.', 'danger')
            return render_template('inventory/form.html', producto=producto)

        # Verificar si el SKU modificado pertenece a otro producto
        existente = Product.query.filter(Product.sku == sku, Product.id != producto.id).first()
        if existente:
            flash(f'El código SKU "{sku}" ya pertenece al producto "{existente.nombre}".', 'danger')
            return render_template('inventory/form.html', producto=producto)

        stock_anterior = producto.cantidad_stock
        cantidad_stock_nueva = limpiar_numero_int(request.form.get('cantidad_stock'), default=0)
        
        # Actualizar Imagen si se sube una nueva
        if 'imagen' in request.files:
            file = request.files['imagen']
            if file and file.filename != '':
                upload_folder = current_app.config.get('UPLOAD_FOLDER', 'static/uploads')
                os.makedirs(upload_folder, exist_ok=True)
                filename = secure_filename(file.filename)
                file.save(os.path.join(upload_folder, filename))
                producto.imagen = filename
                
        producto.sku = sku
        producto.nombre = nombre
        producto.cantidad_stock = cantidad_stock_nueva
        producto.precio_costo = limpiar_numero_float(request.form.get('precio_costo'), default=0.0)
        producto.precio_minimo = limpiar_numero_float(request.form.get('precio_minimo'), default=0.0)
        producto.precio_sugerido = limpiar_numero_float(request.form.get('precio_sugerido'), default=0.0)
        producto.observacion = request.form.get('observacion')
        
        try:
            if stock_anterior != cantidad_stock_nueva:
                ajuste = StockAdjustment(
                    product_id=producto.id,
                    admin_id=current_user.id,
                    tipo_movimiento='Ajuste Manual',
                    stock_anterior=stock_anterior,
                    stock_nuevo=cantidad_stock_nueva
                )
                db.session.add(ajuste)
                
            db.session.commit()
            flash('Producto actualizado correctamente en base de datos.', 'success')
            return redirect(url_for('inventory_bp.index'))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error al actualizar producto: {e}")
            flash('Error en la base de datos al actualizar el producto.', 'danger')

    return render_template('inventory/form.html', producto=producto)

@inventory_bp.route('/historial-ajustes')
@login_required
@admin_or_bodega_required
def historial_ajustes():
    tipo = obtener_tipo_inventario_activo()
    ajustes = StockAdjustment.query.join(Product).filter(Product.tipo_inventario == tipo).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/historial_ajustes.html', ajustes=ajustes)

@inventory_bp.route('/ver/<int:id>', methods=['GET'])
@login_required
@admin_or_bodega_required
def ver_producto(id):
    producto = Product.query.get_or_404(id)
    tipo = obtener_tipo_inventario_activo()
    if producto.tipo_inventario != tipo:
        abort(403)
    ajustes = StockAdjustment.query.filter_by(product_id=id).order_by(StockAdjustment.fecha_ajuste.desc()).all()
    return render_template('inventory/ver.html', producto=producto, ajustes=ajustes)

@inventory_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
@admin_or_bodega_required
def eliminar_producto(id):
    producto = Product.query.get_or_404(id)
    tipo = obtener_tipo_inventario_activo()
    
    if producto.tipo_inventario != tipo:
        abort(403)
        
    from models import SaleDetail, FacturaBodegaDetalle, Loss
    
    # Comprobar si el producto tiene historial que requiera preservación financiera
    tiene_ventas = SaleDetail.query.filter_by(product_id=producto.id).first() is not None
    tiene_facturas = FacturaBodegaDetalle.query.filter_by(producto_id=producto.id).first() is not None
    tiene_perdidas = Loss.query.filter_by(product_id=producto.id).first() is not None

    nombre = producto.nombre
    
    if tiene_ventas or tiene_facturas or tiene_perdidas:
        # Modo Desactivación / Archivado Seguro:
        # Las ventas, recibos, reportes y detalles históricos se mantienen 100% intactos.
        # El producto se desactiva, su stock se ajusta a 0 y se libera su SKU para poder reutilizarlo.
        try:
            if not producto.sku.endswith(f"_DEL_{producto.id}"):
                producto.sku = f"{producto.sku}_DEL_{producto.id}"
            producto.activo = False
            producto.cantidad_stock = 0
            for v in producto.variantes:
                v.cantidad_stock = 0
            db.session.commit()
            flash(f'Producto "{nombre}" fue eliminado del inventario (todas sus ventas pasadas se mantienen intactas).', 'success')
        except Exception as e:
            db.session.rollback()
            flash(f'Error al procesar la eliminación: {str(e)}', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # Si no tiene ventas ni registros dependientes, purgar ajustes y eliminar físicamente
        for ajuste in producto.ajustes_stock:
            db.session.delete(ajuste)
            
        db.session.delete(producto)
        db.session.commit()
        flash(f'Producto "{nombre}" fue eliminado permanentemente del inventario.', 'success')
    except Exception as e:
        db.session.rollback()
        # Fallback de seguridad si existe alguna otra restricción FK
        if not producto.sku.endswith(f"_DEL_{producto.id}"):
            producto.sku = f"{producto.sku}_DEL_{producto.id}"
        producto.activo = False
        producto.cantidad_stock = 0
        db.session.commit()
        flash(f'Producto "{nombre}" fue eliminado del inventario activo.', 'success')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/producto/<int:id>/agregar_variante', methods=['POST'])
@login_required
@admin_or_bodega_required
def agregar_variante(id):
    producto = Product.query.get_or_404(id)
    nombre_variante = request.form.get('nombre_variante')
    cantidad_stock = int(request.form.get('cantidad_stock', 0))
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_sugerido_req = request.form.get('precio_sugerido')

    if not nombre_variante:
        flash('El nombre de la variante es obligatorio.', 'danger')
        return redirect(url_for('inventory_bp.index'))

    nueva_variante = ProductVariant(
        product_id=producto.id,
        nombre_variante=nombre_variante,
        cantidad_stock=cantidad_stock,
        precio_costo=float(precio_costo_req) if precio_costo_req else producto.precio_costo,
        precio_minimo=float(precio_minimo_req) if precio_minimo_req else producto.precio_minimo,
        precio_sugerido=float(precio_sugerido_req) if precio_sugerido_req else producto.precio_sugerido
    )
    try:
        db.session.add(nueva_variante)
        # Opcionalmente descontar o trackear en Kardex? La instrucción solo dice: "crea la ruta para añadir la subcategoría"
        db.session.commit()
        flash(f'Variante "{nombre_variante}" agregada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al agregar la variante.', 'danger')

    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/editar', methods=['POST'])
@login_required
@admin_or_bodega_required
def editar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    variante.nombre_variante = request.form.get('nombre_variante')
    variante.cantidad_stock = int(request.form.get('cantidad_stock', variante.cantidad_stock))
    
    precio_costo_req = request.form.get('precio_costo')
    precio_minimo_req = request.form.get('precio_minimo')
    precio_sugerido_req = request.form.get('precio_sugerido')
    
    if precio_costo_req: variante.precio_costo = float(precio_costo_req)
    if precio_minimo_req: variante.precio_minimo = float(precio_minimo_req)
    if precio_sugerido_req: variante.precio_sugerido = float(precio_sugerido_req)
    
    try:
        db.session.commit()
        flash('Variante editada con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al editar la variante.', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/variante/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_or_bodega_required
def eliminar_variante(id):
    variante = ProductVariant.query.get_or_404(id)
    
    from models import SaleDetail
    # Validar si ya hay ventas facturadas con esta variante para evitar conflictos en el Balance Financiero
    if SaleDetail.query.filter_by(variant_id=variante.id).first():
        flash('Acción denegada: No se puede eliminar una variante que tiene ventas facturadas (por integridad financiera). Sugerencia: Actualiza su stock a 0.', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        nombre = variante.nombre_variante
        db.session.delete(variante)
        db.session.commit()
        flash(f'La subcategoría "{nombre}" fue borrada exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error grave en servidor al eliminar la variante: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))

@inventory_bp.route('/plantilla-importacion')
@login_required
@admin_or_bodega_required
def descargar_plantilla():
    # Crear la estructura de datos
    cols = ['sku', 'nombre', 'subcategoria', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_sugerido', 'observacion']
    df = pd.DataFrame(columns=cols)
    
    # Filas de ejemplo instructivas
    df.loc[0] = ['SKU-001', 'Camiseta Polo', 'Azul / M', 50, 15000, 25000, 35000, 'Algodón Premium']
    df.loc[1] = ['SKU-001', 'Camiseta Polo', 'Rojo / L', 30, 15000, 25000, 35000, 'Algodón Premium']
    df.loc[2] = ['SKU-002', 'Protector Pantalla G7', '', 100, 2000, 5000, 8000, 'Sin subcategorías']
    
    output = BytesIO()
    
    # Usar XlsxWriter como motor para aplicar estilos profesionales
    with pd.ExcelWriter(output, engine='xlsxwriter') as writer:
        df.to_excel(writer, index=False, sheet_name='Plantilla Tekfix')
        
        workbook  = writer.book
        worksheet = writer.sheets['Plantilla Tekfix']
        
        # Formato para el encabezado (Dorado Tekfix)
        header_format = workbook.add_format({
            'bold': True,
            'text_wrap': True,
            'valign': 'vcenter',
            'align': 'center',
            'fg_color': '#DDB856',
            'font_color': '#1A1818',
            'border': 1
        })
        
        # Aplicar formato a los encabezados
        for col_num, value in enumerate(df.columns.values):
            worksheet.write(0, col_num, value, header_format)
            # Auto-ajustar ancho de columna (basado en el largo del texto del header o ejemplo)
            column_len = max(len(str(value)), 15)
            worksheet.set_column(col_num, col_num, column_len)

    output.seek(0)
    return send_file(output, download_name="plantilla_importacion_tekfix.xlsx", as_attachment=True)

@inventory_bp.route('/importar', methods=['POST'])
@login_required
@admin_or_bodega_required
def importar_inventario():
    if 'archivo' not in request.files:
        flash('No se seleccionó ningún archivo.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    archivo = request.files['archivo']
    if archivo.filename == '':
        flash('Ningún archivo seleccionado.', 'danger')
        return redirect(url_for('inventory_bp.index'))
        
    if not (archivo.filename.endswith('.xlsx') or archivo.filename.endswith('.csv')):
        flash('Formato no válido. Solo debes subir archivos .xlsx o .csv', 'warning')
        return redirect(url_for('inventory_bp.index'))
        
    try:
        # Lectura con pandas según la extensión
        if archivo.filename.endswith('.csv'):
            df = pd.read_csv(archivo)
        else:
            df = pd.read_excel(archivo)
            
        required_cols = ['sku', 'nombre', 'cantidad_stock', 'precio_costo', 'precio_minimo', 'precio_sugerido', 'observacion']
        # 'subcategoria' es opcional pero la normalizamos si existe
        
        # Limpieza de encabezados para evitar problemas por mayúsculas o espacios accidentales
        df.columns = [str(c).strip().lower() for c in df.columns]
        
        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            flash(f"El archivo rechazado. Faltan las siguientes columnas: {', '.join(missing)}", 'danger')
            return redirect(url_for('inventory_bp.index'))
            
        tipo = obtener_tipo_inventario_activo()
        creados = 0
        actualizados = 0
        variantes_procesadas = 0
        
        for idx, row in df.iterrows():
            sku_raw = str(row['sku']).strip()
            if not sku_raw or sku_raw.lower() == 'nan':
                continue
                
            # Limpiar cantidades para evitar errores NaN o Nulls
            cant = int(row['cantidad_stock']) if pd.notna(row['cantidad_stock']) else 0
            costo = float(row['precio_costo']) if pd.notna(row['precio_costo']) else 0.0
            minimo = float(row['precio_minimo']) if pd.notna(row['precio_minimo']) else 0.0
            sugerido = float(row['precio_sugerido']) if pd.notna(row['precio_sugerido']) else 0.0
            nombre_val = str(row['nombre']).strip()
            obs_val = str(row['observacion']).strip() if pd.notna(row['observacion']) else ''
            if obs_val.lower() == 'nan':
                obs_val = ''

            sub_raw = str(row['subcategoria']).strip() if 'subcategoria' in row else ''
            if sub_raw.lower() in ['nan', 'none', '']:
                sub_raw = None

            prod = Product.query.filter_by(sku=sku_raw, tipo_inventario=tipo).first()
            
            if not prod:
                # CREAR PRODUCTO BASE PRIMERO
                prod = Product(
                    sku=sku_raw,
                    nombre=nombre_val,
                    tipo_inventario=tipo,
                    cantidad_stock=0, # Empezamos en 0, se llenará abajo
                    precio_costo=costo,
                    precio_minimo=minimo,
                    precio_sugerido=sugerido,
                    observacion=obs_val
                )
                db.session.add(prod)
                db.session.flush()
                creados += 1
            else:
                # Actualizar información general del producto existente
                prod.nombre = nombre_val
                prod.observacion = obs_val
                if not sub_raw: # Si es producto base, actualizamos precios
                    prod.precio_costo = costo
                    prod.precio_minimo = minimo
                    prod.precio_sugerido = sugerido
                actualizados += 1

            if sub_raw:
                # PROCESAR COMO VARIANTE
                var = ProductVariant.query.filter_by(product_id=prod.id, nombre_variante=sub_raw).first()
                if var:
                    stock_ant = var.cantidad_stock
                    var.cantidad_stock += cant
                    # Actualizar precios específicos de la variante si vienen en el excel
                    var.precio_costo = costo
                    var.precio_minimo = minimo
                    var.precio_sugerido = sugerido
                else:
                    stock_ant = 0
                    var = ProductVariant(
                        product_id=prod.id,
                        nombre_variante=sub_raw,
                        cantidad_stock=cant,
                        precio_costo=costo,
                        precio_minimo=minimo,
                        precio_sugerido=sugerido
                    )
                    db.session.add(var)
                
                variantes_procesadas += 1
                
                # Kardex de variante
                if cant > 0:
                    db.session.add(StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f'Entrada Masiva (Subcat: {sub_raw})',
                        stock_anterior=stock_ant,
                        stock_nuevo=var.cantidad_stock
                    ))
            else:
                # PROCESAR COMO PRODUCTO BASE (Sin variante)
                stock_anterior = prod.cantidad_stock
                prod.cantidad_stock += cant
                
                if cant > 0:
                    db.session.add(StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento='Entrada Masiva (Base)',
                        stock_anterior=stock_anterior,
                        stock_nuevo=prod.cantidad_stock
                    ))
                
        db.session.commit()
        flash(f'Carga masiva completada. Productos: {creados} creados / {actualizados} actualizados. Subcategorías procesadas: {variantes_procesadas}.', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Ocurrió un error leyendo las filas de tu archivo: {str(e)}', 'danger')
        
    return redirect(url_for('inventory_bp.index'))



# â”€â”€â”€ MÃ“DULO: INGRESO RÃPIDO DE MERCANCÃA (REABASTECIMIENTO) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@inventory_bp.route('/ingreso-mercancia', methods=['GET'])
@login_required
@admin_or_bodega_required
def ingreso_mercancia():
    """Pantalla visual para recepcionar e ingresar mercancÃ­a nueva."""
    tipo = request.args.get('tipo', 'todos')
    return render_template('inventory/ingreso_mercancia.html', tipo_filtro=tipo)


@inventory_bp.route('/api/buscar-para-ingreso', methods=['GET'])
@login_required
@admin_or_bodega_required
def api_buscar_para_ingreso():
    """Endpoint JSON para buscar productos por SKU o Nombre para reabastecimiento."""
    q = (request.args.get('q') or '').strip().lower()
    if not q:
        return jsonify([])

    from sqlalchemy import or_
    from models import ProductVariant

    # Buscar en productos principales (tienda o juguetes)
    query = Product.query.filter(
        Product.activo == True,
        or_(
            Product.sku.ilike(f'%{q}%'),
            Product.nombre.ilike(f'%{q}%')
        )
    ).limit(30)

    productos = query.all()
    resultados = []

    for p in productos:
        variantes = []
        for v in p.variantes:
            variantes.append({
                'id': v.id,
                'nombre': v.nombre_variante,
                'stock': v.cantidad_stock,
                'precio_costo': float(v.precio_costo or p.precio_costo or 0),
                'precio_minimo': float(v.precio_minimo or p.precio_minimo or 0),
                'precio_sugerido': float(v.precio_sugerido or p.precio_sugerido or 0)
            })

        resultados.append({
            'id': p.id,
            'sku': p.sku,
            'nombre': p.nombre,
            'tipo_inventario': p.tipo_inventario,
            'cantidad_stock': p.cantidad_stock,
            'total_stock': p.total_stock,
            'precio_costo': float(p.precio_costo or 0),
            'precio_minimo': float(p.precio_minimo or 0),
            'precio_sugerido': float(p.precio_sugerido or 0),
            'tiene_variantes': bool(variantes),
            'variantes': variantes
        })

    return jsonify(resultados)


@inventory_bp.route('/api/confirmar-ingreso', methods=['POST'])
@login_required
@admin_or_bodega_required
def api_confirmar_ingreso():
    """Procesa la lista de productos y cantidades ingresadas, actualizando stock y precios."""
    data = request.get_json(silent=True) or []
    if not data or not isinstance(data, list):
        return jsonify({'error': 'No se enviaron productos para ingresar.'}), 400

    from models import ProductVariant
    procesados = 0
    total_unidades = 0
    items_actualizados = []

    try:
        for item in data:
            product_id = item.get('product_id')
            variant_id = item.get('variant_id')
            cant_raw = item.get('cantidad_ingresada')
            nuevo_costo_raw = item.get('nuevo_costo')
            nuevo_minimo_raw = item.get('nuevo_minimo')
            nuevo_sugerido_raw = item.get('nuevo_sugerido')

            cant = limpiar_numero_int(cant_raw, default=0)
            if cant <= 0:
                continue

            prod = Product.query.get(product_id)
            if not prod:
                continue

            # Si es variante especifica
            if variant_id:
                var = ProductVariant.query.get(variant_id)
                if var and var.product_id == prod.id:
                    stock_ant = var.cantidad_stock
                    var.cantidad_stock += cant
                    if nuevo_costo_raw is not None and str(nuevo_costo_raw).strip() != '':
                        var.precio_costo = limpiar_numero_float(nuevo_costo_raw, default=var.precio_costo)
                    if nuevo_minimo_raw is not None and str(nuevo_minimo_raw).strip() != '':
                        var.precio_minimo = limpiar_numero_float(nuevo_minimo_raw, default=var.precio_minimo)
                    if nuevo_sugerido_raw is not None and str(nuevo_sugerido_raw).strip() != '':
                        var.precio_sugerido = limpiar_numero_float(nuevo_sugerido_raw, default=var.precio_sugerido)

                    db.session.add(StockAdjustment(
                        product_id=prod.id,
                        admin_id=current_user.id,
                        tipo_movimiento=f'Ingreso Mercancia (+{cant} uds - {var.nombre_variante})',
                        stock_anterior=stock_ant,
                        stock_nuevo=var.cantidad_stock
                    ))
                    procesados += 1
                    total_unidades += cant
                    items_actualizados.append({
                        'nombre': f"{prod.nombre} ({var.nombre_variante})",
                        'sku': prod.sku,
                        'tipo': prod.tipo_inventario,
                        'stock_anterior': stock_ant,
                        'cant_sumada': cant,
                        'stock_final': var.cantidad_stock
                    })
            else:
                # Producto base
                stock_ant = prod.cantidad_stock
                prod.cantidad_stock += cant
                if nuevo_costo_raw is not None and str(nuevo_costo_raw).strip() != '':
                    prod.precio_costo = limpiar_numero_float(nuevo_costo_raw, default=prod.precio_costo)
                if nuevo_minimo_raw is not None and str(nuevo_minimo_raw).strip() != '':
                    prod.precio_minimo = limpiar_numero_float(nuevo_minimo_raw, default=prod.precio_minimo)
                if nuevo_sugerido_raw is not None and str(nuevo_sugerido_raw).strip() != '':
                    prod.precio_sugerido = limpiar_numero_float(nuevo_sugerido_raw, default=prod.precio_sugerido)

                db.session.add(StockAdjustment(
                    product_id=prod.id,
                    admin_id=current_user.id,
                    tipo_movimiento=f'Ingreso Mercancia (+{cant} uds)',
                    stock_anterior=stock_ant,
                    stock_nuevo=prod.cantidad_stock
                ))
                procesados += 1
                total_unidades += cant
                items_actualizados.append({
                    'nombre': prod.nombre,
                    'sku': prod.sku,
                    'tipo': prod.tipo_inventario,
                    'stock_anterior': stock_ant,
                    'cant_sumada': cant,
                    'stock_final': prod.cantidad_stock
                })

        if procesados == 0:
            return jsonify({'error': 'No se registraron cantidades validas mayores a 0.'}), 400

        db.session.commit()
        return jsonify({
            'success': True,
            'message': f'Se ingresaron exitosamente {total_unidades} unidades distribuidas en {procesados} producto(s).',
            'procesados': procesados,
            'total_unidades': total_unidades,
            'items_actualizados': items_actualizados
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Error interno al procesar el ingreso: {str(e)}'}), 500
